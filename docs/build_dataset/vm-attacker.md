# Prove the detector works — attack from a Kali VM over the LAN

A step-by-step, copy-paste guide to **prove `model.pt` detects a real attacker that is not inside the
cluster**. You bring up the cluster **with the detector already running inside it**, stand up a **Kali Linux
GUI VM** on the node's L2, run the attack suite from it, and watch the in-cluster detector fire — then score
the captured session for **labeled metrics** (recall / precision / F1 / per-class detection).

Companion to [`detector-demo.md`](./detector-demo.md) (the live in-cluster demo),
[`live-detection.md`](./live-detection.md) (what the detector is) and
[`attack-simulation.md`](./attack-simulation.md) (the in-pod attack runner).

> **Scope / safety.** Your **own** local minikube cluster only, as authorized security research. Floods
> use *bounded-safe* rates by default (`-i u2000` / `-i u5000`, `--max-rate 200`); `--intense` unlocks
> full force and can crash a one-node cluster. Never point any of this at infrastructure you don't own.

---

## What this proves (and what it can't)

- **Validate Method A only — `model.pt`** (the two-view GAT trained on *your own* cluster attacks). It is
  the model that understands cluster traffic.
- **Do _not_ use `model_unsw.pt` here.** The UNSW model scores cluster attacks at **F1 0** by design (its
  TTL/feature world is a different network) — that cross-domain gap is a *finding* of the thesis, not a
  bug. See the report's cross-test section.
- **The L3/4 attacks are the headline proof.** `port_scan` and the floods (`syn_flood`, `conn_flood`,
  `udp_flood`, `icmp_flood`) hit the node directly and carry a strong, source-IP-labelled L3/4 signal; the
  detector flags them cleanly.
- **Honest caveat about the L7 app attacks.** From outside, the VM reaches the app through a **NodePort**,
  so the destination port of `http_flood` / `injection` / `brute_force` / `fuzzing` is the nodeport
  (31xxx), not 80. The model's L7 view keys on the in-cluster service ports, so its L7 contribution is
  muted and some L7 classes may be only partly detected. Report this as-is — the L3/4 detections carry the proof.

---

## How the networking works

minikube runs on the **docker driver**: the node is a container at **`192.168.49.2`** on the `minikube`
docker bridge (`192.168.49.0/24`). The Kali VM is attached **at layer 2 onto that same bridge**, so it gets
an address on `192.168.49.0/24` (we use **`192.168.49.50`**) and reaches the node directly. Because it is on
the node's L2, its **real source IP survives to the node's `eth0`** — which is what the detector's capture
sniffs and what `labels.csv` keys the attack labels on (zero NAT, so labeling is reliable).

```
 Kali VM 192.168.49.50 ──L2── br-minikube ──┬── minikube node 192.168.49.2  (eth0 capture sees src=.50)
  (nmap / hping3 / wrk ...)                  └── host 192.168.49.1  (you ssh to .50 from here)
```

---

## 1. Install KVM/libvirt + image tooling (one-time, Arch)

```sh
sudo pacman -S --needed qemu-full libvirt virt-manager dnsmasq edk2-ovmf guestfs-tools p7zip
sudo systemctl enable --now libvirtd
sudo usermod -aG libvirt "$USER"          # then log out/in (or: newgrp libvirt)
sudo virsh net-autostart default && sudo virsh net-start default   # the 'default' NAT network
```

`guestfs-tools` provides `virt-customize` (bakes the attack setup into the Kali image offline — note it's a
*separate* package from `libguestfs`); `p7zip` (or `7zip`) provides `7z` (extracts Kali's prebuilt image). You also need an SSH keypair — the provisioner injects your
public key into the VM:

```sh
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
```

---

## 2. Bring up the cluster **with the detector inside it**

One command starts minikube, installs Istio + access logging + the ingress gateway, deploys Online Boutique,
and deploys the live GAT detector alongside it (so `model.pt` is running **inside** the cluster):

```sh
cd ai-model
./deploy_all.sh                 # minikube + Istio + app + gat-detector, waits until all Ready
```

It prints a summary. Confirm the app is serving, the detector is `2/2`, and note the ingress nodePort:

```sh
kubectl -n kube-system get pods -l app=gat-detector      # gat-detector ... 2/2 Running
kubectl -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.port==80)].nodePort}'; echo
```

> Prereq baked into `deploy_all.sh`: a trained `ai-model/model.pt` must exist (the detector image bakes it
> in). If you only need the detector later, `./08_deploy_detector.sh up` deploys it alone; `./deploy_all.sh
> --down` removes just the detector.

---

## 3. Provision the Kali GUI attacker VM

```sh
sudo ./vm/provision_kali_vm.sh          # creates 'attacker-kali' at 192.168.49.50, bridged to the node's L2
```

It autodetects the docker bridge, downloads Kali's **official prebuilt qemu image** (cached, ~4 GB), and
**bakes the setup in offline with `virt-customize`** (no cloud-init): injects your SSH key for `kali`,
enables sshd, grants `kali` passwordless sudo, drops the `fuzz.txt`/`inj.txt` wordlists, pins the static
`192.168.49.50`, and installs `wrk`/`ffuf`/`slowhttptest` on first boot (`nmap`/`hping3`/`ncat`/`curl` ship
with Kali). First boot takes ~1–2 minutes.

Open the **GUI** (login `kali` / `kali`):

```sh
virt-viewer attacker-kali        # or open it in virt-manager
```

Verify it is ready and can reach the node:

```sh
ssh kali@192.168.49.50 'cat READY; which hping3 nmap ffuf wrk slowhttptest ncat curl'
ssh kali@192.168.49.50 "ping -c1 $(minikube ip)"
ssh kali@192.168.49.50 "curl -s -o /dev/null -w '%{http_code}\n' http://$(minikube ip):$(kubectl -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.port==80)].nodePort}')/"
```

The last command should print `200`. If `ping`/`curl` fail, see **Troubleshooting**. (New VM → if SSH warns
the host key changed, run `ssh-keygen -R 192.168.49.50` once.)

---

## 4. Run the attack + capture session (over the LAN)

`09_attack_from_vm.sh` drives everything: it snapshots pods, starts the L7 log stream and the L3/4 pcap
capture, runs each attack **on the Kali VM over SSH** (retargeted to the node), writes a `labels.csv` keyed
on the VM's source IP, then stops the capture and fetches the pcaps — a `session_<split>_<UTC>/` directory.

Dry-run first (nothing executed):

```sh
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --vm-user kali --dry-run --only port_scan,syn_flood
```

L3/4 headline attacks (clean, strong signal), then the full suite:

```sh
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --vm-user kali --split test --only port_scan,syn_flood,conn_flood,udp_flood,icmp_flood --build
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --vm-user kali --split test --rounds 2 --build
```

Useful flags: `--rounds N`, `--dur 30`, `--gap 45`, `--only a,b`, `--skip a,b`, `--no-l34`, `--intense`,
`--node-ip`, `--gw-port`, `--build` (also builds netflows + scores). `--build` needs `flowtools:local` and
the model venv (`ai-model/.venv`). **Always pass `--vm-user kali`** (the default is `ubuntu`).

---

## 5. Watch the in-cluster detector fire (the live proof)

While/after the session runs, the detector that is **already inside the cluster** scores the same traffic in
~60 s windows and writes alerts:

```sh
./08_deploy_detector.sh alerts          # dump the in-pod /alerts/alerts.csv
./08_deploy_detector.sh logs            # or follow live (Ctrl-C to stop; detector keeps running)
```

You should see alert counts rise during the attack windows and stay quiet on the normal baseline. This is
the headline: the deployed model detects a real external attacker live.

---

## 6. Score the captured session with Method A (labeled metrics)

If you passed `--build`, `netflows.csv` + `alerts.csv` already exist. Otherwise:

```sh
SESS=$(ls -dt session_test_* | head -1)
./04_pcap_to_flows.sh "$SESS/pcaps" "$SESS/labels.csv" "$SESS/dataset/netflows.csv"
.venv/bin/python predict.py --checkpoint model.pt --netflows "$SESS/dataset/netflows.csv" --all --out "$SESS/alerts.csv"
```

`predict.py` prints the proof when the file carries labels:

```
scored N flows -> M alerts (..%) at threshold 0.411
ground-truth check (file has labels):
  recall 0.9xx | precision 0.9xx | F1 0.9xx | false-positive rate 0.0xx
  per-class detection (alert rate):
    syn_flood  0.99x (detected, n=...) | port_scan 0.9xx (detected, n=...) | ... | normal 0.0xx (false-alarm)
```

Sanity + the slide figure:

```sh
grep -c '192.168.49.50' "$SESS/dataset/netflows.csv"              # attacker flows present (> 0)
cut -d, -f2 "$SESS/alerts.csv" | sort | uniq -c | sort -rn | head # alerts dominated by 192.168.49.50
.venv/bin/python report/vm_session_report.py "$SESS"             # writes $SESS/vm_detection.png
```

---

## 7. Teardown

```sh
./03_capture_pcap.sh stop >/dev/null 2>&1 || true   # if a capture is still running
sudo ./vm/provision_kali_vm.sh --destroy            # remove the Kali VM + its overlay disk
./deploy_all.sh --down                              # remove just the detector (optional)
minikube stop                                       # or: minikube delete
```

---

## Success criteria

- Baseline normal traffic → low false-alarm rate on the `normal` class and a quiet detector.
- Each L3/4 attack window → high per-class detection (floods and port scan near 1.0) and rising live alerts.
- Alerts overwhelmingly carry the attacker's source IP `192.168.49.50`.
- A single headline number: recall / F1 over the attack flows from `predict.py`.

---

## Troubleshooting

- **VM can't `ping` the node.** Check `ssh kali@192.168.49.50 'ip -br a'` — you should see
  `192.168.49.50/24` on the bridged NIC. If it's missing, the NetworkManager static-IP profile didn't apply:
  in the Kali GUI, set the second wired connection to Manual `192.168.49.50/24` (no gateway), or re-run the
  provisioner. Confirm the bridge with `docker network inspect minikube -f '{{.Id}}'` → `br-<first 12>`. If
  your minikube subnet isn't `192.168.49.0/24`, pass matching `--ip`/`--vm-ip`.
- **`ssh` key rejected / host key changed.** New VM → run `ssh-keygen -R 192.168.49.50` once. The provisioner
  injects `~/.ssh/id_ed25519.pub` (or `id_rsa.pub`); pass `--pubkey-file <path>` if your key lives elsewhere.
  Give first boot a minute.
- **`wrk`/`ffuf`/`slowhttptest` missing.** First-boot install needs the NAT NIC online; wait a minute, then
  `ssh kali@192.168.49.50 'cat READY'`. To install by hand: `sudo apt update && sudo apt install -y wrk ffuf slowhttptest`.
- **`curl` to the nodeport fails but `ping` works.** The ingress gateway may lack a NodePort. Re-check
  `kubectl -n istio-system get svc istio-ingressgateway`; pass `--gw-port <port>`, or expose it
  (`kubectl -n istio-system patch svc istio-ingressgateway -p '{"spec":{"type":"NodePort"}}'`).
- **Flows show source IP `192.168.49.2` (the node), not `.50`.** Traffic is being NAT'd — not the L2 path.
  Ensure the VM's bridged NIC is on the docker bridge and it attacks `192.168.49.2` directly. Without the
  real source IP, `labels.csv` can only label by time window (and would tag background traffic too).
- **No attack flows in `netflows.csv`.** Confirm the detector/`03_capture_pcap.sh` was capturing during the
  attacks, pcaps were fetched into `$SESS/pcaps`, and attacks hit `$(minikube ip)`. Re-run a short L3/4-only
  session and watch `$SESS/attacks/*.log`.
- **An L7 class has low detection.** Expected — see the NodePort caveat at the top. Lead with the L3/4 results.
- **libguestfs/`virt-customize` errors building the appliance.** Ensure `libguestfs` is installed and
  `/dev/kvm` is accessible; retry (the first run builds a supermin appliance).

---

## Files

| File | Role |
|---|---|
| `ai-model/deploy_all.sh` | one command: minikube + Istio + app + the in-cluster detector |
| `ai-model/vm/provision_kali_vm.sh` | create/destroy the Kali GUI attacker VM (prebuilt image, virt-customize, bridged to the node) |
| `ai-model/09_attack_from_vm.sh` | run the attack suite from the VM over SSH, capture, label, build + score (`--vm-user kali`) |
| `ai-model/08_deploy_detector.sh` | the in-cluster detector: `up` / `down` / `logs` / `alerts` |
| `ai-model/report/vm_session_report.py` | confusion-matrix + per-class figure for the session |
| `ai-model/predict.py` | score a `netflows.csv` with `model.pt`, print recall/precision/F1/FPR |

> The earlier headless Ubuntu attacker (`vm/provision_attacker_vm.sh` + `vm/cloud-init.*`) is kept for
> reference but superseded by the Kali VM above.
