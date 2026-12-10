# Prove the detector works — attack from an external VM

A step-by-step, copy-paste guide to **prove `model.pt` detects a real attacker that is not inside the
cluster**. You stand up a separate **KVM/libvirt virtual machine**, point it at your own minikube node,
run the attack suite from it, capture the traffic, score it with the cluster-trained two-view GAT, and
read **labeled metrics** (recall / precision / F1 / per-class detection).

Companion to [`attack-simulation.md`](./attack-simulation.md) (the in-pod attack runner),
[`detector-demo.md`](./detector-demo.md) (the live in-cluster demo) and
[`live-detection.md`](./live-detection.md) (what the detector is).

> **Scope / safety.** Your **own** local minikube cluster only, as authorized security research. Floods
> use *bounded-safe* rates by default (`-i u2000` / `-i u5000`, `--max-rate 200`); `--intense` unlocks
> full force and can crash a one-node cluster. Never point any of this at infrastructure you don't own.

---

## What this proves (and what it can't)

- **Validate Method A only — `model.pt`** (the two-view GAT trained on *your own* cluster attacks). It is
  the model that understands cluster traffic.
- **Do _not_ use `model_unsw.pt` here.** The UNSW model scores cluster attacks at **F1 0** by design (its
  TTL/feature world is a different network) — that cross-domain gap is a *finding* of the thesis, not a
  bug, and it means the UNSW model cannot detect your cluster's attacks. See the report's cross-test section.
- **The L3/4 attacks are the headline proof.** `port_scan` and the floods (`syn_flood`, `conn_flood`,
  `udp_flood`, `icmp_flood`) hit the node directly and carry a strong, source-IP-labelled L3/4 signal; the
  detector flags them cleanly.
- **Honest caveat about the L7 app attacks.** From outside, the VM reaches the app through a **NodePort**,
  so the destination port of `http_flood` / `injection` / `brute_force` / `fuzzing` is the nodeport
  (31xxx), not 80. The model's L7 view keys on the in-cluster service ports, so its L7 contribution is
  muted and some L7 classes may be only partly detected. Report this as-is — it is expected, and the L3/4
  detections carry the proof.

---

## How the networking works

minikube here runs on the **docker driver**: the node is a container at **`192.168.49.2`** on the
`minikube` docker bridge (`192.168.49.0/24`). The attacker VM is attached **at layer 2 onto that same
bridge**, so it gets an address on `192.168.49.0/24` (we use **`192.168.49.50`**) and reaches the node
directly. Because it is on the node's L2, its **real source IP survives to the node's `eth0`** — which is
what the capture DaemonSet sniffs and what `labels.csv` keys the attack labels on.

```
 attacker VM 192.168.49.50 ──L2── br-minikube ──┬── minikube node 192.168.49.2  (eth0 capture sees src=.50)
   (nmap / hping3 / wrk ...)                     └── host 192.168.49.1  (you ssh to .50 from here)
```

> Alternative (cleaner L2, but recreates the cluster): run minikube with the **`kvm2`** driver and attach
> both the node and this VM to one libvirt network. Not required — the docker-bridge attach above keeps
> your existing cluster.

---

## 1. Install KVM/libvirt (one-time, Arch)

```sh
sudo pacman -S --needed qemu-full libvirt virt-manager dnsmasq edk2-ovmf
sudo systemctl enable --now libvirtd
sudo usermod -aG libvirt "$USER"          # then log out/in (or: newgrp libvirt)
virsh -c qemu:///system net-list --all    # the 'default' NAT network should be active
# if 'default' is inactive:
sudo virsh net-autostart default && sudo virsh net-start default
```

You also need an SSH keypair (the provisioner injects your public key into the VM):

```sh
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
```

---

## 2. Bring the cluster up

```sh
minikube start --cpus=4 --memory 4096 --disk-size 32g
cd ai-model
./00_setup_istio.sh                 # Istio + JSON access logging + ingress gateway; add --restart-app if pods predate Istio
cd ..   && skaffold run             # deploy Online Boutique (frontend, loadgenerator, authservice, ...) from the repo root
cd ai-model
docker build -f Dockerfile.flowtools -t flowtools:local .   # needed to turn pcaps into netflows.csv (step 5)
```

Confirm the app is serving and note the ingress nodePort (the VM's L7 target):

```sh
kubectl get pods            # all Running
kubectl -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.port==80)].nodePort}'; echo
```

---

## 3. Provision the attacker VM

From `ai-model/vm/`:

```sh
cd ai-model/vm
./provision_attacker_vm.sh          # creates 'attacker-vm' at 192.168.49.50, bridged to br-minikube
```

It autodetects the docker bridge (`docker network inspect minikube`), downloads an Ubuntu cloud image
(cached), injects your SSH key, and cloud-init-installs the same toolbox as `Dockerfile.attacker`
(`nmap`, `ncat`, `hping3`, `slowhttptest`, `wrk`, `curl`, `ffuf`). First boot takes ~1–2 minutes.

Verify it is ready and can reach the node:

```sh
ssh ubuntu@192.168.49.50 'cat READY; which hping3 nmap ffuf wrk slowhttptest ncat curl'
ssh ubuntu@192.168.49.50 "ping -c1 $(minikube ip)"
ssh ubuntu@192.168.49.50 "curl -s -o /dev/null -w '%{http_code}\n' http://$(minikube ip):$(kubectl -n istio-system get svc istio-ingressgateway -o jsonpath='{.spec.ports[?(@.port==80)].nodePort}')/"
```

The last command should print `200`. If `ping`/`curl` fail, see **Troubleshooting**.

---

## 4. Run the attack + capture session

The orchestrator `09_attack_from_vm.sh` drives the whole thing: it snapshots pods, starts the L7 log
stream and the L3/4 pcap capture, runs each attack **on the VM over SSH** (retargeted to the node), writes
a `labels.csv` keyed on the VM's source IP, then stops the capture and fetches the pcaps. It produces a
`session_<split>_<UTC>/` directory identical in shape to the in-pod runner.

Dry-run first to see exactly what will run (nothing is executed):

```sh
cd ai-model
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --dry-run --only port_scan,syn_flood
```

Then the real run. Start with the L3/4 headline attacks (clean, strong signal), 2 rounds:

```sh
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --split test --only port_scan,syn_flood,conn_flood,udp_flood,icmp_flood --build
```

Or the full suite (adds the L7 app attacks; read the L7 caveat above):

```sh
./09_attack_from_vm.sh --vm-ip 192.168.49.50 --split test --rounds 2 --build
```

Useful flags: `--rounds N`, `--dur 30`, `--gap 45`, `--only a,b`, `--skip a,b`, `--no-l34`, `--intense`,
`--node-ip`, `--gw-port`, `--build` (also builds netflows + scores). `--build` needs `flowtools:local`
and the model venv (`ai-model/.venv`).

---

## 5. Build the netflows (if you didn't pass `--build`)

```sh
SESS=$(ls -dt session_test_* | head -1)        # newest session
./04_pcap_to_flows.sh "$SESS/pcaps" "$SESS/labels.csv" "$SESS/dataset/netflows.csv"
```

Sanity check that the attacker's flows are labeled (not `normal`) and carry the VM's source IP:

```sh
awk -F, 'NR>1 && $NF!="normal"{print $4"->"$6" "$NF}' "$SESS/dataset/netflows.csv" | sort | uniq -c | head
grep -c '192.168.49.50' "$SESS/dataset/netflows.csv"      # should be > 0
```

---

## 6. Score with Method A and read the metrics

```sh
.venv/bin/python predict.py --checkpoint model.pt --netflows "$SESS/dataset/netflows.csv" --all --out "$SESS/alerts.csv"
```

`predict.py` prints the proof when the file carries labels:

```
scored N flows -> M alerts (..%) at threshold 0.411
top 10 alerts by p_attack:  ...
ground-truth check (file has labels):
  recall 0.9xx | precision 0.9xx | F1 0.9xx | false-positive rate 0.0xx
  per-class detection (alert rate):
    syn_flood    0.99x (detected, n=...)
    port_scan    0.9xx (detected, n=...)
    ...
    normal       0.0xx (false-alarm, n=...)
```

Confirm the alerts concentrate on the attacker:

```sh
cut -d, -f2 "$SESS/alerts.csv" | sort | uniq -c | sort -rn | head    # saddr column; 192.168.49.50 dominates
```

Optional figure for the slides (confusion matrix + per-class detection):

```sh
.venv/bin/python report/vm_session_report.py "$SESS"    # writes $SESS/vm_detection.png
```

---

## 7. Teardown

```sh
./03_capture_pcap.sh stop >/dev/null 2>&1 || true        # if a capture is still running
./vm/provision_attacker_vm.sh --destroy                  # remove the VM + its disk
minikube stop                                            # or: minikube delete
```

---

## Success criteria

- Baseline normal traffic → low false-alarm rate on the `normal` class.
- Each L3/4 attack window → high per-class detection (floods and port scan near 1.0).
- Alerts overwhelmingly carry the attacker's source IP `192.168.49.50`.
- A single headline number: recall / F1 over the attack flows from `predict.py`.

---

## Troubleshooting

- **VM can't `ping` the node.** The bridge NIC may not be attached or addressed. Check
  `ssh ubuntu@192.168.49.50 'ip -br a'` — you should see `192.168.49.50/24` on the second NIC. Re-run the
  provisioner; confirm the bridge name with `docker network inspect minikube -f '{{.Id}}'` →
  `br-<first 12 chars>` and that `ip -br link` lists it. If your minikube subnet isn't `192.168.49.0/24`,
  pass a matching `--ip` to the provisioner and `--vm-ip` to the runner.
- **`curl` to the nodeport fails but `ping` works.** The ingress gateway may not have a NodePort. Re-check
  `kubectl -n istio-system get svc istio-ingressgateway`; pass `--gw-port <port>` to the runner, or expose
  it (`kubectl -n istio-system patch svc istio-ingressgateway -p '{"spec":{"type":"NodePort"}}'`).
- **Flows show source IP `192.168.49.2` (the node), not `.50`.** Traffic is being NAT'd — you're going
  through a routed/published path, not the L2 bridge. Make sure the VM's **second NIC is on the docker
  bridge** and it attacks `192.168.49.2` directly (not `127.0.0.1`, not a `minikube tunnel` IP). Without
  the real source IP, `labels.csv` can only label by time window (and would tag background traffic too).
- **No attack flows in `netflows.csv`.** The capture or target was wrong. Confirm `./03_capture_pcap.sh`
  was running during the attacks, that pcaps were fetched into `$SESS/pcaps`, and that the attacks hit
  `$(minikube ip)`. Re-run a short L3/4-only session and watch `$SESS/attacks/*.log`.
- **An L7 class has low detection.** Expected — see the NodePort caveat at the top. Lead with the L3/4
  results; mention the L7 limitation honestly.
- **`ssh` prompts for a password / key rejected.** The provisioner injects `~/.ssh/id_ed25519.pub` (or
  `id_rsa.pub`). Pass `--pubkey "$(cat <path>)"` if your key lives elsewhere, and give cloud-init a minute
  on first boot.

---

## Files

| File | Role |
|---|---|
| `ai-model/vm/provision_attacker_vm.sh` | create/destroy the KVM attacker VM (bridged to the minikube node) |
| `ai-model/vm/cloud-init.user-data` | tools + user + SSH key for the VM (mirrors `Dockerfile.attacker`) |
| `ai-model/vm/cloud-init.network-config` | two NICs: NAT (internet) + bridge (attack path, static `.50`) |
| `ai-model/09_attack_from_vm.sh` | run the attack suite from the VM, capture, label, build + score |
| `ai-model/report/vm_session_report.py` | confusion-matrix + per-class figure for the session |
| `ai-model/predict.py` | score a `netflows.csv` with `model.pt`, print recall/precision/F1/FPR |
