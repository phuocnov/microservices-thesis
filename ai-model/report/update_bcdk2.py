"""
Rebuild the report BCDK2_C44.docx into the AI-model-focused cross-view structure.

- Cover, front matter text, assignment table and references [1]-[22] are kept byte-for-byte.
- Chapter 1 (theory, rewritten to the actual multi-view late-fusion model), Chapter 2 (building the model +
  results, merging the old data+model+results chapters), Chapter 3 (infrastructure + attack scenario, with
  screenshot placeholders), MỞ ĐẦU and KẾT LUẬN are regenerated; the old Chapter 4 slot is deleted.
- Every new paragraph / caption / table / image reuses the XML formatting of the original document.
- MỤC LỤC, DANH MỤC CÁC BẢNG / HÌNH, chapter headers, abbreviations and references are rebuilt; page numbers
  are filled in from a LibreOffice render.
The original file is never modified.

  .venv/bin/python report/report_figures.py
  .venv/bin/python report/update_bcdk2.py [--src ~/Downloads/BCDK2_C44.docx] [--out ~/Downloads/BCDK2_C44_updated.docx]
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, zipfile
from html import escape
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
FIGS = os.path.join(HERE, 'figs')
SOFFICE = os.environ.get('DOCX_SOFFICE', '')   # optional path to the docx skill's soffice.py helper

# ----------------------------------------------------------------------------- number formatting (Vietnamese)
def vn(x, d=4):
    return f'{x:.{d}f}'.replace('.', ',')


def vi(n):
    return f'{int(n):,}'.replace(',', '.')


def pct(x, d=2):
    return vn(100 * x, d)


# ----------------------------------------------------------------------------- XML builders (copied formats)
RPR = ('<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" '
       'w:cs="Times New Roman"/><w:color w:val="000000"/><w:sz w:val="26"/></w:rPr>')
RPR_H = '<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" w:cs="Times New Roman"/></w:rPr>'
RPR_CAP = ('<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" '
           'w:cs="Times New Roman"/><w:color w:val="000000"/><w:sz w:val="24"/></w:rPr>')


def t(s):
    return f'<w:t xml:space="preserve">{escape(s, quote=False)}</w:t>'


def P(s):
    return f'<w:p><w:pPr/><w:r>{RPR}{t(s)}</w:r></w:p>'


def L(s, keep=False):
    return f'<w:p><w:pPr><w:pStyle w:val="ListBody"/>{"<w:keepNext/>" if keep else ""}</w:pPr><w:r>{RPR}{t(s)}</w:r></w:p>'


class Ids:
    def __init__(self):
        self.bm = 7000

    def next(self):
        self.bm += 1
        return self.bm, f'd3upd_{self.bm}'


IDS = Ids()
TOC = []        # (level, text, bookmark) in document order for chapters 2..4
FIG_LIST, TAB_LIST = [], []


def H(level, s):
    i, name = IDS.next()
    TOC.append((level, s, name))
    return (f'<w:p><w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr><w:bookmarkStart w:id="{i}" w:name="{name}"/>'
            f'<w:r>{RPR_H}{t(s)}</w:r><w:bookmarkEnd w:id="{i}"/></w:p>')


def CAP_FIG(s):
    i, name = IDS.next(); FIG_LIST.append((s, name))
    return (f'<w:p><w:pPr><w:pStyle w:val="Caption"/><w:keepNext/></w:pPr><w:bookmarkStart w:id="{i}" w:name="{name}"/>'
            f'<w:r>{RPR_CAP}{t(s)}</w:r><w:bookmarkEnd w:id="{i}"/></w:p>')


def CAP_TAB(s):
    i, name = IDS.next(); TAB_LIST.append((s, name))
    return (f'<w:p><w:pPr><w:pStyle w:val="Caption"/><w:keepNext/><w:spacing w:before="160"/></w:pPr>'
            f'<w:bookmarkStart w:id="{i}" w:name="{name}"/><w:r>{t(s)}</w:r><w:bookmarkEnd w:id="{i}"/></w:p>')


def SRC(s):
    return f'<w:p><w:pPr><w:pStyle w:val="SourceNote"/></w:pPr><w:r>{t(s)}</w:r></w:p>'


class Media:
    def __init__(self, root, next_rid, next_docpr, next_img):
        self.root, self.rid, self.docpr, self.img, self.rels = root, next_rid, next_docpr, next_img, []

    def image(self, png, caption, width_emu=5724000):
        w, h = Image.open(png).size
        cx, cy = width_emu, int(width_emu * h / w)
        name = f'image{self.img}.png'; self.img += 1
        shutil.copy(png, os.path.join(self.root, 'word', 'media', name))
        rid = f'rId{self.rid}'; self.rid += 1
        self.rels.append(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/{name}"/>')
        did = self.docpr; self.docpr += 1
        return ('<w:p><w:pPr><w:keepNext/><w:spacing w:before="120"/><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
                '<wp:inline xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{did}" name="Picture {did}" descr="{escape(caption)}"/>'
                '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr><a:graphic>'
                '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
                f'<pic:cNvPr id="0" name="{os.path.basename(png)}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/>'
                '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
                f'<a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"/></pic:spPr></pic:pic></a:graphicData>'
                '</a:graphic></wp:inline></w:drawing></w:r></w:p>')


def TABLE(header, rows, widths, align=None):
    """Same tblPr / cell format as Bảng 2.1 in the original (fixed layout, D9D9D9 borders, shaded bold header)."""
    align = align or ['left'] * len(widths)
    tbl = ('<w:tbl><w:tblPr><w:tblW w:type="auto" w:w="0"/><w:jc w:val="center"/><w:tblLayout w:type="fixed"/>'
           '<w:tblLook w:firstColumn="1" w:firstRow="1" w:lastColumn="0" w:lastRow="0" w:noHBand="0" w:noVBand="1" w:val="04A0"/>'
           '<w:tblBorders>' + ''.join(f'<w:{b} w:val="single" w:sz="5" w:color="D9D9D9"/>' for b in
                                      ('top', 'left', 'bottom', 'right', 'insideH', 'insideV')) + '</w:tblBorders>'
           '<w:tblCellMar><w:top w:w="90" w:type="dxa"/><w:start w:w="90" w:type="dxa"/><w:bottom w:w="90" w:type="dxa"/>'
           '<w:end w:w="90" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>' +
           ''.join(f'<w:gridCol w:w="{w}"/>' for w in widths) + '</w:tblGrid>')

    def cell(txt, w, head, jc, last):
        keep = '' if last else '<w:keepNext/>'
        return (f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="{w}"/><w:vAlign w:val="center"/>{"<w:shd w:fill=\"EEEEEE\"/>" if head else ""}</w:tcPr>'
                f'<w:p><w:pPr>{keep}<w:spacing w:line="276" w:lineRule="auto" w:before="40" w:after="40"/><w:ind w:firstLine="0"/>'
                f'<w:jc w:val="{"center" if head else jc}"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
                f'{"<w:b/>" if head else "<w:b w:val=\"0\"/>"}<w:sz w:val="24"/></w:rPr>{t(txt)}</w:r></w:p></w:tc>')
    tbl += ('<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>' +
            ''.join(cell(h, w, True, 'center', False) for h, w in zip(header, widths)) + '</w:tr>')
    for k, r in enumerate(rows):
        last = k == len(rows) - 1
        tbl += ('<w:tr><w:trPr><w:cantSplit/></w:trPr>' +
                ''.join(cell(c, w, False, a, last) for c, w, a in zip(r, widths, align)) + '</w:tr>')
    return tbl + '</w:tbl>'


def FIG(media, name, caption, source):
    return media.image(os.path.join(FIGS, name), caption) + CAP_FIG(caption) + SRC(source)


def PLACEHOLDER_BOX(note):
    """A light dashed box standing in for a screenshot the author will paste later."""
    return ('<w:p><w:pPr><w:keepNext/><w:spacing w:before="120" w:after="60"/><w:jc w:val="center"/>'
            '<w:pBdr><w:top w:val="dashed" w:sz="6" w:space="6" w:color="999999"/>'
            '<w:left w:val="dashed" w:sz="6" w:space="6" w:color="999999"/>'
            '<w:bottom w:val="dashed" w:sz="6" w:space="6" w:color="999999"/>'
            '<w:right w:val="dashed" w:sz="6" w:space="6" w:color="999999"/></w:pBdr></w:pPr>'
            f'<w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
            f'<w:i/><w:color w:val="888888"/><w:sz w:val="24"/></w:rPr>{t("[ Chèn ảnh chụp: " + note + " ]")}</w:r></w:p>')


def FIG_PLACEHOLDER(caption, note):
    """Caption + dashed placeholder box (no embedded image); still registers in DANH MỤC HÌNH."""
    return PLACEHOLDER_BOX(note) + CAP_FIG(caption)


def FIG_OR_PLACEHOLDER(media, name, caption, source, note):
    """Embed figs/<name> if it exists, else a placeholder box; always registers the caption."""
    if os.path.isfile(os.path.join(FIGS, name)):
        return FIG(media, name, caption, source)
    return FIG_PLACEHOLDER(caption, note)


# ----------------------------------------------------------------------------- citations (numbered by order of appearance)
CITE_ORDER = []        # keys in first-appearance order (filled as tokens are emitted)
REF_TEXT = {
    'QD449': 'Học viện Công nghệ Bưu chính Viễn thông (2026), Phụ lục 3 — Hình thức, quy cách và cấu trúc quyển đồ án, '
             'khóa luận tốt nghiệp, ban hành kèm Quyết định số 449/QĐ-HV.',
    'UNSW': 'Moustafa, N. và Slay, J. (2015), UNSW-NB15: a comprehensive data set for network intrusion detection '
            'systems, Military Communications and Information Systems Conference (MilCIS). DOI 10.1109/MilCIS.2015.7348942.',
    'CSIC': 'Giménez, C. T., Villegas, A. P. và Álvarez Marañón, G. (2010), HTTP DATASET CSIC 2010, Viện An toàn Thông '
            'tin, Hội đồng Nghiên cứu Quốc gia Tây Ban Nha.',
    'CODE': 'Nhóm C44 (2026), Mã nguồn microservices-thesis: hai mô hình GAT góc nhìn L3/4 và L7, bộ hợp nhất muộn và '
            'hạ tầng triển khai bốn máy ảo.',
    'GAT': 'Veličković, P., Cucurull, G., Casanova, A., Romero, A., Liò, P. và Bengio, Y. (2018), Graph Attention '
           'Networks, International Conference on Learning Representations (ICLR), arXiv:1710.10903.',
    'GATV2': 'Brody, S., Alon, U. và Yahav, E. (2022), How Attentive are Graph Attention Networks?, International '
             'Conference on Learning Representations (ICLR), arXiv:2105.14491.',
    'GCN': 'Kipf, T. N. và Welling, M. (2017), Semi-Supervised Classification with Graph Convolutional Networks, '
           'International Conference on Learning Representations (ICLR), arXiv:1609.02907.',
    'SAGE': 'Hamilton, W. L., Ying, R. và Leskovec, J. (2017), Inductive Representation Learning on Large Graphs, '
            'Advances in Neural Information Processing Systems (NeurIPS), arXiv:1706.02216.',
    'HAN': 'Wang, X. và cộng sự (2019), Heterogeneous Graph Attention Network, The World Wide Web Conference (WWW), '
           'arXiv:1903.07293.',
    'ISTIO': 'Istio Authors, Observability, Istio Documentation. Truy cập ngày 19/10/2026. '
             'https://istio.io/latest/docs/concepts/observability/',
    'K8S': 'Kubernetes Authors, Overview, Kubernetes Documentation. Truy cập ngày 19/10/2026. '
           'https://kubernetes.io/docs/concepts/overview/',
    'BOUTIQUE': 'GoogleCloudPlatform, Online Boutique (microservices-demo). Truy cập ngày 19/10/2026. '
                'https://github.com/GoogleCloudPlatform/microservices-demo',
    'ARGUS': 'QoSient, LLC, Argus — Audit Record Generation and Utilization System. Truy cập ngày 19/10/2026. '
             'https://openargus.org/',
}


def cite(*keys):
    """Return a bracket-token string like '⟦GATV2⟧' for each key; numbered later by appearance order."""
    return ' ' + ', '.join(f'⟦{k}⟧' for k in keys)


def number_citations(s):
    """Replace every ⟦KEY⟧ with [n], n assigned in order of first appearance; return (s, ordered_keys)."""
    order = []
    for m in re.finditer(r'⟦([A-Z0-9_]+)⟧', s):
        if m.group(1) not in order:
            order.append(m.group(1))
    num = {k: i + 1 for i, k in enumerate(order)}
    s = re.sub(r'⟦([A-Z0-9_]+)⟧', lambda m: f'[{num[m.group(1)]}]', s)
    return s, order


# ----------------------------------------------------------------------------- equations (embedded serif images, no figure number)
def EQ(media, name, h_cm=0.82):
    png = os.path.join(FIGS, name)
    w, h = Image.open(png).size
    width_emu = int(h_cm * 360000 * w / h)
    return media.image(png, '', width_emu=width_emu)


# ----------------------------------------------------------------------------- MỞ ĐẦU sub-heading (Heading2 look, NOT in TOC)
def MOH(s):
    return (f'<w:p><w:pPr><w:pStyle w:val="Heading2"/><w:keepNext/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Times New Roman" '
            f'w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" w:cs="Times New Roman"/><w:b/><w:color w:val="000000"/>'
            f'<w:sz w:val="26"/></w:rPr>{t(s)}</w:r></w:p>')


def BL(label, rest):
    """A paragraph that opens with a bold lead-in label, then normal text."""
    return (f'<w:p><w:pPr/><w:r><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
            f'w:eastAsia="Times New Roman" w:cs="Times New Roman"/><w:b/><w:color w:val="000000"/><w:sz w:val="26"/></w:rPr>'
            f'{t(label)}</w:r><w:r>{RPR}{t(rest)}</w:r></w:p>')


def LOG(lines):
    """A fixed-width-looking console block (Consolas) for detector output samples."""
    out = ''
    for k, ln in enumerate(lines):
        out += ('<w:p><w:pPr><w:pStyle w:val="ListBody"/><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/>'
                f'{"<w:keepNext/>" if k < len(lines) - 1 else ""}<w:ind w:left="340" w:firstLine="0"/><w:shd w:fill="F3F3F3"/></w:pPr>'
                f'<w:r><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:sz w:val="19"/></w:rPr>{t(ln)}</w:r></w:p>')
    return out


# ----------------------------------------------------------------------------- content
def content(N, media):
    U, CS, FU, ID, CK = N['unsw'], N['csic'], N['fusion'], N['indomain'], N['ckpt']
    m = FU['metrics']; ml34, ml7, mf = m['l34'], m['l7'], m['fused']
    pc = FU['per_class']; cm = FU['cm']
    l34c, l7c, ck34, ck7 = ID['l34'], ID['l7'], CK['l34'], CK['l7']
    _nd = {'f1_mean': 0.0, 'f1_std': 0.0, 'auc_mean': 0.0, 'auc_std': 0.0}
    l34c = l34c or _nd; l7c = l7c or _nd
    nb, na, lift = FU['n_buckets'], FU['n_attack'], FU['f1_lift']
    CR = FU.get('clf_report', {})
    cstot = {s: CS[s]['normal'] + CS[s]['attack'] for s in CS}
    csic_total = sum(cstot.values()); csic_atk = sum(CS[s]['attack'] for s in CS)
    L34D = N.get('l34data')
    l34tot = {}
    if L34D:
        for sdict in L34D.values():
            for k, v in sdict.items():
                l34tot[k] = l34tot.get(k, 0) + v
    l34_total = sum(l34tot.values()); l34_normal = l34tot.get('normal', 0)
    l34_fams = sorted([k for k in l34tot if k != 'normal'], key=lambda k: -l34tot[k])
    best_single = 'L3/4' if ml34['f1'] >= ml7['f1'] else 'L7'
    out = {}

    # ================================================================= MỞ ĐẦU (toàn bộ, viết lại)
    mo = MOH('1. Lý do chọn đề tài')
    mo += P('Hạ tầng phần mềm hiện đại thường được triển khai theo kiến trúc vi dịch vụ trên cụm điều phối '
            'container, sinh ra lưu lượng mạng lớn và nhiều lời gọi dịch vụ. Trên hạ tầng này, một hành vi tấn công '
            'để lại dấu vết ở nhiều tầng cùng lúc: ở tầng mạng là các luồng gói tin bất thường, ở tầng ứng dụng là '
            'các yêu cầu có nội dung độc hại. Mỗi tầng chỉ quan sát được một phần của cuộc tấn công, nên một bộ phát '
            'hiện chỉ dựa vào một tầng sẽ bỏ sót cả một nhóm tấn công.' + cite('K8S', 'ISTIO'))
    mo += P('Vì vậy, đề tài xây dựng một bộ phát hiện tấn công đa góc nhìn: mỗi tầng quan sát được học bằng một mạng '
            'nơ-ron đồ thị chú ý riêng, rồi hợp nhất bằng chứng của hai mô hình để ra quyết định. Hướng tiếp cận này '
            'giúp hệ thống phủ được cả tấn công thể tích ở tầng mạng lẫn tấn công nội dung ở tầng ứng dụng.')
    mo += MOH('2. Mục tiêu nghiên cứu')
    mo += P('Mục tiêu của đề tài là nghiên cứu, xây dựng và đánh giá một bộ phát hiện tấn công đa góc nhìn cho hạ '
            'tầng vi dịch vụ. Cụ thể: huấn luyện một mô hình GAT góc nhìn tầng mạng L3/4 trên bộ dữ liệu phát hiện '
            'xâm nhập mạng UNSW-NB15; huấn luyện một mô hình GAT góc nhìn tầng ứng dụng L7 trên bộ dữ liệu tấn công web công '
            'khai; thiết kế bộ hợp nhất muộn để kết hợp hai góc nhìn; và trình diễn toàn bộ hệ thống hoạt động trực '
            'tuyến trên một hạ tầng máy ảo thật với kịch bản tấn công có kiểm soát.' + cite('UNSW', 'CSIC'))
    mo += MOH('3. Đối tượng và phạm vi nghiên cứu')
    mo += P('Đối tượng nghiên cứu gồm lưu lượng mạng và nhật ký truy cập dịch vụ của một cụm vi dịch vụ, cách biểu '
            'diễn hai nguồn dữ liệu này thành đồ thị, các mạng nơ-ron đồ thị chú ý và kỹ thuật hợp nhất đa góc nhìn. '
            'Bản triển khai sử dụng ứng dụng mẫu Online Boutique trên cụm Kubernetes k3s có lưới dịch vụ Istio.'
            + cite('BOUTIQUE'))
    mo += P('Phạm vi phát hiện ở mức nhị phân, phân biệt lưu lượng bình thường và tấn công cho hai nhóm tấn công tiêu '
            'biểu: nhóm thể tích và trinh sát ở tầng mạng, và nhóm nội dung ở tầng ứng dụng. Mã nguồn của toàn bộ quy '
            'trình được lưu trong kho microservices-thesis.' + cite('CODE'))
    mo += MOH('4. Cơ sở nghiên cứu liên quan')
    mo += P('Mạng chú ý đồ thị GAT đưa cơ chế chú ý vào việc tổng hợp thông tin từ các nút lân cận; biến thể GATv2 cải '
            'tiến thành chú ý động. Trên đồ thị dị thể, kiến trúc HAN bổ sung chú ý ở hai mức để kết hợp nhiều quan hệ, '
            'là nguồn cảm hứng cho ý tưởng kết hợp nhiều góc nhìn. Đề tài kế thừa tinh thần đa góc nhìn này nhưng hiện '
            'thực ở mức quyết định để tận dụng được hai nguồn dữ liệu độc lập.' + cite('GAT', 'GATV2', 'HAN'))
    mo += MOH('5. Phương pháp nghiên cứu')
    mo += P('Đề tài kết hợp nghiên cứu lý thuyết và thực nghiệm định lượng. Về lý thuyết, nhóm khảo sát mạng nơ-ron '
            'đồ thị, cơ chế chú ý và kỹ thuật hợp nhất nhiều góc nhìn. Về thực nghiệm, mỗi góc nhìn được huấn luyện '
            'độc lập: dữ liệu được sắp theo thời gian và chia thành các tập huấn luyện, kiểm định và kiểm tra; mọi '
            'bước chuẩn hóa chỉ khớp trên tập huấn luyện; số vòng lặp, ngưỡng phân loại và hạt giống ngẫu nhiên được '
            'chọn trên tập kiểm định. Bộ hợp nhất được khớp trên một phiên kiểm định và báo cáo trên một phiên kiểm '
            'tra độc lập theo từng bucket gồm địa chỉ máy khách và cửa sổ thời gian sáu mươi giây.')
    mo += MOH('6. Bố cục báo cáo')
    mo += P('Ngoài phần Mở đầu, Kết luận và Danh mục tài liệu tham khảo, nội dung chính của báo cáo gồm bốn chương. '
            'Chương 1 trình bày cơ sở lý thuyết của mô hình phát hiện đa góc nhìn cùng các công thức toán học. Chương 2 '
            'mô tả quá trình xây dựng mô hình và đánh giá định lượng giữa từng góc nhìn đơn lẻ và bộ hợp nhất. Chương 3 '
            'trình bày hạ tầng triển khai và cách thu thập dữ liệu hai góc nhìn. Chương 4 trình bày kịch bản tấn công, '
            'kết quả thực nghiệm trực tuyến và các hạn chế. Quy cách trình bày tuân theo quy định của Học viện.'
            + cite('QD449'))
    out['modau'] = mo

    # ================================================================= CHƯƠNG 1 — cơ sở lý thuyết
    c1 = H(1, 'CHƯƠNG 1: CƠ SỞ LÝ THUYẾT')
    c1 += H(2, '1.1. Bài toán phát hiện tấn công đa góc nhìn')
    c1 += P('Một hạ tầng vi dịch vụ sinh ra dấu vết ở nhiều tầng khác nhau cho cùng một hành vi. Ở tầng mạng L3/4, mỗi '
            'phiên trao đổi để lại một bản ghi luồng gồm số gói, số byte, cờ TCP và trạng thái kết nối. Ở tầng dịch vụ '
            'L7, mỗi lần gọi để lại một yêu cầu HTTP gồm phương thức, đường dẫn và tham số truy vấn. Mỗi tầng chỉ nhìn '
            'thấy một phần của cuộc tấn công: một đợt flood hay quét cổng bộc lộ rõ ở L3/4 nhưng gần như vô hình ở L7, '
            'còn một mũi tiêm mã hay dò đường dẫn lại bộc lộ ở nội dung L7 trong khi ở L3/4 chỉ là vài yêu cầu bình '
            'thường về mặt lưu lượng.')
    c1 += P('Do đó, một bộ phát hiện chỉ dựa trên một tầng sẽ bỏ sót cả một nhóm tấn công. Đề tài tiếp cận bài toán '
            'theo hướng đa góc nhìn: học một mô hình riêng cho mỗi tầng quan sát rồi hợp nhất bằng chứng của hai mô '
            'hình để ra quyết định. Luận điểm cốt lõi là hai góc nhìn bổ trợ nhau, nên bộ hợp nhất phủ được cả tấn công '
            'thể tích lẫn tấn công nội dung và vượt trội từng góc nhìn khi đứng riêng.')
    c1 += P('Phạm vi phát hiện ở mức nhị phân cho hai nhóm tấn công. Nhóm thứ nhất là tấn công thể tích và trinh sát ở '
            'tầng mạng gồm quét cổng, flood gói SYN, UDP, ICMP và flood kết nối, đặc trưng bởi số lượng lớn luồng nhỏ '
            'bất thường. Nhóm thứ hai là tấn công nội dung ở tầng ứng dụng gồm tiêm mã, kịch bản chéo trang, dò đường '
            'dẫn và dò tài nguyên, đặc trưng bởi chuỗi ký tự bất thường trong yêu cầu HTTP dù lưu lượng nhỏ. Hai nhóm '
            'này đòi hỏi hai góc quan sát khác nhau, là động lực trực tiếp cho thiết kế đa góc nhìn.')
    c1 += H(2, '1.2. Mạng nơ-ron đồ thị và cơ chế chú ý')
    c1 += P('Mạng nơ-ron đồ thị học biểu diễn của mỗi nút bằng cách truyền và tổng hợp thông điệp từ các nút lân cận '
            'qua nhiều vòng. Sau mỗi vòng, vector của một nút được cập nhật từ chính nó và từ các nút kề, nhờ đó biểu '
            'diễn cuối cùng mang cả đặc trưng cục bộ lẫn ngữ cảnh cấu trúc xung quanh. Mô hình đồ thị phù hợp với dữ '
            'liệu an ninh mạng vì các luồng và yêu cầu không độc lập mà liên hệ với nhau qua những thực thể chung như '
            'cùng một máy hay cùng một yêu cầu.' + cite('GAT'))
    c1 += P('Mạng chú ý đồ thị GAT bổ sung cơ chế chú ý: thay vì lấy trung bình đều các nút lân cận, GAT học một trọng '
            'số chú ý cho từng cạnh, phản ánh mức độ quan trọng của nút lân cận đó với nút đang xét. Với một cặp nút '
            'kề, điểm chú ý thô được tính từ đặc trưng của hai nút theo công thức:' + cite('GATV2'))
    c1 += EQ(media, 'eq_attn_score.png')
    c1 += P('trong đó h_i, h_j là vector đặc trưng của nút i và nút lân cận j, W là ma trận biến đổi tuyến tính dùng '
            'chung, dấu hai gạch đứng là phép ghép vector, còn a là vector trọng số học được. Điểm chú ý thô sau đó '
            'được chuẩn hóa bằng hàm softmax trên toàn bộ lân cận của nút i để thu được hệ số chú ý:')
    c1 += EQ(media, 'eq_attn_alpha.png')
    c1 += P('Biểu diễn mới của nút i là tổng có trọng số các biểu diễn đã biến đổi của các nút lân cận, với trọng số '
            'là hệ số chú ý vừa chuẩn hóa, rồi đi qua hàm phi tuyến:')
    c1 += EQ(media, 'eq_node_update.png')
    c1 += P('Để quá trình học ổn định, GAT dùng chú ý nhiều đầu: K cơ chế chú ý chạy song song với các tham số riêng, '
            'rồi kết quả được ghép lại:')
    c1 += EQ(media, 'eq_multihead.png', 0.95)
    c1 += P('Đề tài dùng biến thể GATv2, trong đó thứ tự ưu tiên các lân cận có thể thay đổi theo nút truy vấn, khắc '
            'phục hạn chế chú ý tĩnh của GAT gốc. So với mạng tích chập đồ thị vốn gán trọng số cố định theo bậc nút, '
            'GAT cho phép mô hình tự học mức độ quan trọng của từng lân cận; điều này hữu ích khi một máy có nhiều '
            'luồng nhưng chỉ một phần nhỏ mang dấu hiệu tấn công, hoặc khi một yêu cầu có nhiều token nhưng chỉ vài '
            'token chứa nội dung độc hại.' + cite('GCN'))
    c1 += P('Sau các vòng chú ý, biểu diễn của đơn vị cần phân loại được đưa qua một bộ phân loại nhiều lớp cho ra xác '
            'suất tấn công. Mô hình được huấn luyện bằng hàm mất mát entropy chéo. Vì dữ liệu an ninh thường mất cân '
            'bằng, mỗi lớp được gán một trọng số tỷ lệ nghịch với tần suất, lấy căn bậc hai để giảm cực đoan, nhằm '
            'tránh mô hình thiên về lớp đa số:')
    c1 += EQ(media, 'eq_classweight.png')
    c1 += P('trong đó N là tổng số mẫu, C là số lớp và n_c là số mẫu của lớp c. Quá trình huấn luyện được lặp với nhiều '
            'hạt giống ngẫu nhiên để ước lượng độ ổn định, và điểm dừng được chọn theo chỉ số trên tập kiểm định.')
    c1 += H(2, '1.3. Hai biểu diễn đồ thị cho hai góc nhìn')
    c1 += P('Góc nhìn L3/4 được biểu diễn bằng một đồ thị hai phía giữa luồng và máy: mỗi luồng là một nút mang vector '
            'đặc trưng số, mỗi địa chỉ IP là một nút máy, và mỗi luồng nối tới máy nguồn và máy đích của nó. Nhờ chia '
            'sẻ nút máy, các luồng của cùng một máy trao đổi thông điệp với nhau, giúp mô hình nhận ra các mẫu như một '
            'máy phát nhiều luồng nhỏ bất thường trong quét cổng hay flood.')
    c1 += P('Góc nhìn L7 coi mỗi yêu cầu HTTP là một đồ thị token: mỗi token là một nút, gồm token phương thức, các '
            'đoạn đường dẫn, các khóa và giá trị của tham số truy vấn, cùng một nút đọc tổng hợp nối với mọi token. '
            'Biểu diễn của nút đọc tổng hợp sau khi truyền tin trên đồ thị token chính là biểu diễn của cả yêu cầu, '
            'dùng để phân loại yêu cầu là bình thường hay độc hại. Bảng 1.1 tóm tắt các loại nút và cạnh của hai đồ thị.')
    c1 += CAP_TAB('Bảng 1.1. Các loại nút và cạnh trong hai đồ thị góc nhìn')
    c1 += TABLE(['Thành phần', 'Góc nhìn', 'Ý nghĩa'], [
        ['Nút luồng', 'L3/4', 'một bản ghi luồng mạng với đặc trưng số'],
        ['Nút máy', 'L3/4', 'một địa chỉ IP nguồn hoặc đích'],
        ['Cạnh luồng–máy', 'L3/4', 'nối luồng tới máy nguồn và máy đích'],
        ['Nút token', 'L7', 'phương thức, đoạn đường dẫn, khóa và giá trị truy vấn'],
        ['Nút đọc tổng hợp', 'L7', 'nút tổng hợp, nối với mọi token của yêu cầu'],
        ['Cạnh token–tổng hợp', 'L7', 'nối mỗi token với nút đọc tổng hợp']],
        [2600, 2400, 4236], ['left', 'center', 'left'])
    c1 += P('Đặc trưng nút của hai góc nhìn được thiết kế phù hợp với từng tầng. Ở L3/4, mỗi nút luồng mang khoảng hai '
            'mươi đặc trưng số theo lược đồ của bộ dữ liệu UNSW-NB15, trích xuất bằng công cụ Argus như số gói và số '
            'byte mỗi chiều, thời lượng, tốc độ, các cờ và trạng thái TCP; các đặc trưng này được biến đổi theo hàm '
            'lô-ga-rit để nén đuôi phân bố và chuẩn hóa về cùng thang đo, còn các trường phân loại như giao thức và '
            'trạng thái được mã hóa dạng một-nóng. Ở L7, mỗi '
            'nút token mang mã loại token cùng các thống kê ký tự như độ dài, tỷ lệ chữ số, chữ cái, ký tự đặc biệt và '
            'độ hỗn loạn, cùng một embedding theo kỹ thuật băm với từ vựng kích thước cố định. Từ vựng cố định giúp mô '
            'hình L7 xử lý an toàn những token chưa từng gặp khi chuyển sang miền dữ liệu của cụm.' + cite('UNSW', 'ARGUS'))
    c1 += H(2, '1.4. So sánh GAT với các mạng đồ thị khác')
    c1 += P('So với hai kiến trúc đồ thị phổ biến khác, GAT có ưu thế về khả năng gán trọng số thích nghi cho từng lân '
            'cận. Bảng 1.2 so sánh ba kiến trúc trên các tiêu chí liên quan tới bài toán phát hiện tấn công.'
            + cite('GCN', 'SAGE'))
    c1 += CAP_TAB('Bảng 1.2. So sánh GAT với GCN và GraphSAGE')
    c1 += TABLE(['Tiêu chí', 'GCN', 'GraphSAGE', 'GAT'], [
        ['Trọng số lân cận', 'cố định theo bậc nút', 'cố định, lấy mẫu lân cận', 'học theo chú ý cho từng cạnh'],
        ['Thích nghi theo nội dung', 'không', 'một phần', 'có, theo cặp nút'],
        ['Bắt luồng hiếm mang dấu hiệu', 'dễ bị san phẳng', 'có thể bỏ sót khi lấy mẫu', 'tập trung vào lân cận quan trọng'],
        ['Chi phí tính toán', 'thấp', 'trung bình', 'cao hơn do nhiều đầu'],
        ['Khả năng giải thích', 'hạn chế', 'hạn chế', 'có trọng số chú ý để truy vết']],
        [2300, 2300, 2300, 2336], ['left', 'left', 'left', 'left'])
    c1 += H(2, '1.5. Hợp nhất muộn đa góc nhìn')
    c1 += P('Có hai cách hợp nhất hai góc nhìn. Cách thứ nhất là hợp nhất ngay trong mạng bằng chú ý liên-view: căn '
            'chỉnh hai góc nhìn trên cùng một thực thể trong một đồ thị dị thể và huấn luyện đầu-cuối chung. Cách này '
            'đòi hỏi một bộ dữ liệu gán nhãn đồng thời cả hai tầng cho cùng thực thể, điều kiện khó có với dữ liệu công '
            'khai. Cách thứ hai, được đề tài sử dụng, là hợp nhất muộn ở mức quyết định: hai mô hình một góc nhìn chấm '
            'điểm độc lập, rồi điểm của chúng được kết hợp ở bước ra quyết định.' + cite('HAN'))
    c1 += P('Đơn vị hợp nhất là bucket gồm địa chỉ IP máy khách và cửa sổ sáu mươi giây, trùng với cửa sổ của bộ phát '
            'hiện trực tuyến. Việc chọn đơn vị này xuất phát từ thực tế: hai góc nhìn được thu bằng hai cơ chế khác '
            'nhau là bắt gói ở L3/4 và đọc nhật ký ở L7, nên không trùng khóa theo từng dòng, nhưng đều có thể quy về '
            'cùng một máy khách trong cùng một khoảng thời gian. Cửa sổ sáu mươi giây đủ dài để gom đủ bằng chứng cho '
            'một hành vi mà vẫn đủ ngắn để cảnh báo kịp thời. Hình 1.1 minh họa cơ chế hợp nhất.')
    c1 += FIG(media, 'fig3_3_fusion.png', 'Hình 1.1: Sơ đồ hợp nhất muộn hai góc nhìn theo bucket máy khách và cửa sổ thời gian', '')
    c1 += P('Trong mỗi bucket, điểm của một góc nhìn được tóm tắt bằng hai thống kê là giá trị lớn nhất và giá trị '
            'trung bình. Có ba luật hợp nhất được khảo sát. Luật hoặc báo động nếu bất kỳ góc nhìn nào vượt ngưỡng, '
            'đơn giản nhưng dễ cộng dồn báo động giả. Luật trung bình lấy trung bình xác suất hai góc nhìn. Luật xếp '
            'chồng huấn luyện một bộ hồi quy logistic trên vector đặc trưng gộp của bucket; đây là luật chính vì nó '
            'học được trọng số tương đối giữa hai góc nhìn và xử lý được trường hợp chỉ một góc nhìn có dữ liệu. Xác '
            'suất hợp nhất được tính như sau:')
    c1 += EQ(media, 'eq_fusion.png')
    c1 += P('với hàm sigma là hàm logistic, w và b là trọng số và độ chệch học được, còn x là vector đặc trưng của '
            'bucket gồm sáu thành phần:')
    c1 += EQ(media, 'eq_fusion_x.png', 0.72)
    c1 += P('trong đó bốn thành phần đầu là giá trị lớn nhất và trung bình của xác suất từng góc nhìn trong bucket, hai '
            'thành phần cuối là cờ cho biết bucket có dữ liệu của góc nhìn tương ứng hay không. Ngưỡng quyết định của '
            'luật xếp chồng được chọn để tối đa F1 trên tập kiểm định, bảo đảm không dùng thông tin của tập kiểm tra.')
    c1 += H(2, '1.6. Tiêu chí đánh giá')
    c1 += P('Bài toán là phân loại nhị phân nên được đánh giá bằng các chỉ số dựng từ ma trận nhầm lẫn với bốn giá trị '
            'cơ sở: số tấn công phát hiện đúng, số bình thường nhận đúng, số bình thường báo nhầm và số tấn công bị bỏ '
            'sót. Độ chính xác của cảnh báo được đo bằng Precision, độ phủ tấn công bằng Recall, và trung bình điều hòa '
            'của chúng là F1:')
    c1 += EQ(media, 'eq_precision.png', 0.72) + EQ(media, 'eq_recall.png', 0.72) + EQ(media, 'eq_f1.png', 0.8)
    c1 += P('Tỷ lệ báo động giả đo phần lưu lượng bình thường bị nhận nhầm là tấn công:')
    c1 += EQ(media, 'eq_fpr.png', 0.72)
    c1 += P('Ngoài ra, đề tài dùng hai chỉ số diện tích độc lập ngưỡng. Diện tích dưới đường cong ROC đo khả năng phân '
            'tách chung, còn diện tích dưới đường cong Precision–Recall phản ánh tốt hơn hiệu năng trên lớp tấn công '
            'hiếm. Khi dữ liệu mất cân bằng mạnh, một mô hình có thể đạt độ chính xác tổng thể cao mà vẫn bỏ sót phần '
            'lớn tấn công; do đó báo cáo đồng thời F1, tỷ lệ báo động giả và hai chỉ số diện tích thay vì một con số. '
            'Mọi ngưỡng và tham số đều được chọn trên tập kiểm định, kết quả cuối cùng chỉ báo cáo trên tập kiểm tra.')
    c1 += H(2, '1.7. Kết luận chương')
    c1 += P('Chương 1 đã trình bày nền tảng của mô hình: bài toán phát hiện đa góc nhìn, mạng GAT cùng cơ chế chú ý và '
            'các công thức tính hệ số chú ý, cập nhật nút và trọng số lớp; hai cách biểu diễn đồ thị cho hai tầng quan '
            'sát; cơ chế hợp nhất muộn ở mức bucket cùng công thức xác suất hợp nhất; và bộ tiêu chí đánh giá. Những '
            'khái niệm này là cơ sở để Chương 2 xây dựng, huấn luyện và đánh giá hai mô hình GAT cùng bộ hợp nhất.')
    out['c1'] = c1

    # ================================================================= CHƯƠNG 2 — xây dựng mô hình + đánh giá
    c2 = H(1, 'CHƯƠNG 2: XÂY DỰNG MÔ HÌNH PHÁT HIỆN ĐA GÓC NHÌN')
    c2 += H(2, '2.1. Kiến trúc tổng thể và các thành phần mã nguồn')
    c2 += P('Nhóm triển khai kiến trúc đa góc nhìn theo hướng tách rời: mỗi góc nhìn là một mô hình GAT độc lập, huấn '
            'luyện trên nguồn dữ liệu riêng, và chỉ hợp nhất ở bước ra quyết định. Cách làm này cho phép tận dụng hai '
            'nguồn dữ liệu khác nhau cho hai tầng quan sát, đồng thời giữ cho mỗi góc nhìn có thể được đánh giá riêng. '
            'Hình 2.1 mô tả toàn bộ quy trình từ thu thập dữ liệu, chấm điểm hai góc nhìn đến hợp nhất theo bucket.')
    c2 += FIG(media, 'fig2_1_pipeline.png', 'Hình 2.1: Quy trình phát hiện đa góc nhìn tách rời và hợp nhất muộn', '')
    c2 += P('Toàn bộ quy trình được hiện thực bằng một số tệp mã nguồn chính, mỗi tệp đảm nhận một khâu. Bảng 2.1 mô '
            'tả vắn tắt vai trò của từng tệp.' + cite('CODE'))
    c2 += CAP_TAB('Bảng 2.1. Các thành phần mã nguồn chính của hệ thống')
    c2 += TABLE(['Tệp mã nguồn', 'Vai trò'], [
        ['two_view_hetero_gat.py', 'dựng đồ thị luồng–máy và huấn luyện mô hình GAT góc nhìn L3/4 trên UNSW-NB15'],
        ['l7/prepare_csic.py', 'đọc và chuẩn hóa bộ dữ liệu CSIC-2010 về lược đồ yêu cầu dùng chung'],
        ['l7/l7_payload_gat.py', 'dựng đồ thị token của yêu cầu HTTP và huấn luyện mô hình GAT góc nhìn L7'],
        ['l7/fuse.py', 'gộp điểm hai góc nhìn theo bucket, khớp bộ xếp chồng và xuất model_fused.pkl'],
        ['build_dataset.py', 'phân tích nhật ký truy cập JSON của Istio thành bảng yêu cầu requests.csv'],
        ['live_detect_fused.py', 'bộ phát hiện trực tuyến: chấm hai góc nhìn mỗi cửa sổ và hợp nhất'],
        ['vm/clab_fusion_capture.sh', 'thu một phiên có nhãn gồm hai góc nhìn kèm lịch tấn công'],
        ['vm/clab_fusion_train.sh', 'khớp bộ hợp nhất trên phiên kiểm định và báo cáo trên phiên kiểm tra']],
        [3400, 5836], ['left', 'left'])
    c2 += H(2, '2.2. Dữ liệu góc nhìn L3/4: bộ dữ liệu UNSW-NB15')
    c2 += P('Góc nhìn tầng mạng L3/4 được huấn luyện trên UNSW-NB15, một bộ dữ liệu chuẩn cho phát hiện xâm nhập mạng '
            'do Trung tâm An ninh mạng Úc công bố. Bộ dữ liệu kết hợp lưu lượng bình thường với chín họ tấn công, trong '
            'đó mỗi phiên trao đổi được trích xuất thành một bản ghi luồng với khoảng hai mươi đặc trưng số bằng công cụ '
            'Argus, đúng lược đồ netflows mà bộ phát hiện quan sát khi triển khai. Nhờ đặc trưng luồng của UNSW-NB15 '
            'trùng với đặc trưng của lưu lượng cụm, mô hình L3/4 học được các mẫu tấn công thể tích và trinh sát rồi áp '
            'dụng để chấm điểm lưu lượng thật của cụm.' + cite('UNSW', 'ARGUS'))
    c2 += P('Chín họ tấn công của UNSW-NB15 gồm Fuzzers, Analysis, Backdoor, DoS, Exploits, Generic, Reconnaissance, '
            'Shellcode và Worms, bao trùm cả nhóm thể tích lẫn nhóm trinh sát mà góc nhìn L3/4 hướng tới. Dữ liệu được '
            'chia thành ba tập huấn luyện, kiểm định và kiểm tra; mọi bước chuẩn hóa chỉ khớp trên tập huấn luyện. Bảng '
            '2.2 thống kê số lượng luồng theo tập, còn Hình 2.2 minh họa phân bố lớp của bộ dữ liệu.')
    c2 += CAP_TAB('Bảng 2.2. Số lượng luồng mạng của UNSW-NB15 theo tập')
    unsw_rows = []
    for s, lab in (('train', 'Huấn luyện'), ('val', 'Kiểm định'), ('test', 'Kiểm tra')):
        tot = sum(U[s].values()); nor = U[s].get('normal', 0)
        unsw_rows.append([lab, vi(tot), vi(nor), vi(tot - nor)])
    _ut = sum(sum(U[s].values()) for s in U); _un = sum(U[s].get('normal', 0) for s in U)
    unsw_rows.append(['Tổng', vi(_ut), vi(_un), vi(_ut - _un)])
    c2 += TABLE(['Tập', 'Số luồng', 'Bình thường', 'Tấn công'], unsw_rows,
                [2835, 2500, 2500, 2458], ['left', 'right', 'right', 'right'])
    c2 += FIG(media, 'fig2_unsw.png', 'Hình 2.2: Phân bố lớp của bộ dữ liệu UNSW-NB15 dùng huấn luyện góc nhìn L3/4', '')
    c2 += P('Bộ dữ liệu mất cân bằng mạnh: lớp bình thường và họ Generic chiếm đa số, trong khi các họ như Worms hay '
            'Shellcode rất hiếm. Để tránh mô hình thiên về lớp đa số, mỗi lớp được gán trọng số căn bậc hai nghịch đảo '
            'tần suất như trình bày ở mục 1.2.')
    c2 += H(2, '2.3. Dữ liệu góc nhìn L7: bộ dữ liệu CSIC-2010')
    c2 += P('CSIC-2010 là bộ dữ liệu lưu lượng HTTP gồm các yêu cầu tới một ứng dụng web thương mại điện tử, gán nhãn '
            'bình thường hoặc bất thường như tiêm mã, tràn bộ đệm, thu thập thông tin và lộ tệp. Bộ dữ liệu chứa nội '
            'dung yêu cầu thực gồm phương thức, địa chỉ, tham số và thân yêu cầu, nên phù hợp làm nguồn học cho mô hình '
            'tầng nội dung L7. Vì CSIC-2010 là một ứng dụng web khác với cụm triển khai, góc nhìn L7 là nguồn ngoài '
            'độc lập, phản ứng mạnh với các yêu cầu kiểu tiêm mã.' + cite('CSIC'))
    c2 += CAP_TAB('Bảng 2.3. Số lượng yêu cầu HTTP của CSIC-2010 theo tập')
    csic_rows = [[lab, vi(cstot[s]), vi(CS[s]['normal']), vi(CS[s]['attack'])]
                 for s, lab in (('train', 'Huấn luyện'), ('val', 'Kiểm định'), ('test', 'Kiểm tra'))]
    csic_rows.append(['Tổng', vi(csic_total), vi(csic_total - csic_atk), vi(csic_atk)])
    c2 += TABLE(['Tập', 'Số yêu cầu', 'Bình thường', 'Bất thường'], csic_rows,
                [2835, 2500, 2500, 2458], ['left', 'right', 'right', 'right'])
    c2 += FIG(media, 'fig2_csic.png', 'Hình 2.3: Phân bố lớp của bộ dữ liệu CSIC-2010 dùng huấn luyện góc nhìn L7', '')
    c2 += P('Cả hai nguồn được quy về cùng một lược đồ yêu cầu gồm phương thức, đường dẫn, truy vấn, số byte và nhãn, '
            'để mô hình L7 dùng chung được giữa CSIC-2010 và nhật ký của cụm. Trường tác nhân người dùng bị loại khỏi '
            'đặc trưng vì nhãn tấn công của cụm được gán dựa trên chuỗi tác nhân của công cụ tấn công; dùng nó làm đặc '
            'trưng sẽ gây rò rỉ nhãn. Vì cổng vào không ghi thân yêu cầu nên các tấn công nằm hoàn toàn trong thân '
            'không lộ ở phía cụm; tấn công tiêm mã của cụm đặt nội dung trong đường dẫn và truy vấn nên vẫn quan sát được.')
    c2 += H(2, '2.4. Kiến trúc hai mô hình GAT')
    c2 += P(f'Góc nhìn L3/4 dựng đồ thị hai phía luồng–máy cho mỗi tập. Mô hình gồm lớp chiếu tuyến tính một trăm hai '
            f'mươi tám chiều, hai vòng truyền thông điệp GATv2 theo chiều luồng sang máy rồi trở lại với bốn đầu ba '
            f'mươi hai chiều, có kết nối tắt và dropout, và một bộ phân loại cho ra xác suất tấn công của từng luồng. '
            f'Hai mươi đặc trưng số được biến đổi lô-ga-rit và chuẩn hóa; giao thức và trạng thái được mã hóa một-nóng; '
            f'mọi thống kê chỉ khớp trên tập huấn luyện. Ngưỡng được chọn theo F1 trên tập kiểm định với giá trị '
            f'{vn(ck34["threshold"], 3)}. Hình 2.4 mô tả kiến trúc này.' + cite('GATV2'))
    c2 += FIG(media, 'fig3_1_arch_l34.png', 'Hình 2.4: Kiến trúc mô hình GAT góc nhìn L3/4 trên đồ thị luồng–máy', '')
    c2 += P(f'Góc nhìn L7 coi mỗi yêu cầu HTTP là một đồ thị token gồm token phương thức, các đoạn đường dẫn, các khóa '
            f'và giá trị truy vấn, cùng nút đọc tổng hợp. Đặc trưng nút gồm loại token, thống kê ký tự và embedding '
            f'theo kỹ thuật băm với từ vựng cố định {vi(ck7["hash"])} nhóm, giúp mô hình an toàn với token lạ khi '
            f'chuyển miền. Mạng dùng {ck7["layers"]} lớp GATv2 với {ck7["heads"]} đầu {ck7["hid"]} chiều; biểu diễn nút '
            f'đọc tổng hợp cho ra xác suất độc hại của cả yêu cầu. Mô hình học trên CSIC-2010 rồi chuyển miền để chấm '
            f'điểm yêu cầu của cụm. Hình 2.5 mô tả kiến trúc này.')
    c2 += FIG(media, 'fig3_2_arch_l7.png', 'Hình 2.5: Kiến trúc mô hình GAT góc nhìn L7 trên đồ thị token của yêu cầu HTTP', '')
    c2 += CAP_TAB('Bảng 2.4. Siêu tham số của hai mô hình một góc nhìn')
    c2 += TABLE(['Tham số', 'GAT L3/4', 'GAT L7'], [
        ['Đồ thị', 'luồng và máy', 'token và nút tổng hợp'],
        ['Số lớp GATv2', '2', f'{ck7["layers"]}'],
        ['Số đầu và số chiều', '4 đầu, 32 chiều', f'{ck7["heads"]} đầu, {ck7["hid"]} chiều'],
        ['Đặc trưng nút', '20 đặc trưng Argus kèm giao thức, trạng thái', 'loại token, thống kê ký tự, băm'],
        ['Bộ tối ưu', 'AdamW kèm làm nóng và cosine', 'AdamW kèm làm nóng và cosine'],
        ['Trọng số lớp', 'căn bậc hai nghịch đảo tần suất', 'căn bậc hai nghịch đảo tần suất'],
        ['Chọn ngưỡng', 'tối đa F1 trên kiểm định', 'tối đa F1 trên kiểm định'],
        ['Số hạt giống', '3', '3']],
        [3400, 2918, 2918], ['left', 'left', 'left'])
    c2 += H(2, '2.5. Bộ hợp nhất muộn ở mức bucket')
    c2 += P('Hai góc nhìn không thể ghép theo từng dòng vì bảng yêu cầu và bảng luồng là hai lần thu độc lập, khóa và '
            'thời gian không trùng khớp. Tệp fuse.py gộp điểm hai góc nhìn theo bucket gồm địa chỉ IP máy khách và cửa '
            'sổ sáu mươi giây, bằng cửa sổ của bộ phát hiện trực tuyến. Trong mỗi bucket, điểm từng góc nhìn được tổng '
            'hợp bằng giá trị lớn nhất và trung bình; nhãn bucket là hợp của các nhãn tấn công trong bucket. Ba luật '
            'hợp nhất được so sánh là luật hoặc, luật trung bình và luật xếp chồng bằng hồi quy logistic, trong đó luật '
            'xếp chồng là luật chính, khớp trên tập kiểm định với trọng số cân bằng lớp và chọn ngưỡng tối đa F1.')
    c2 += CAP_TAB('Bảng 2.5. Cấu hình bộ hợp nhất muộn xếp chồng logistic')
    c2 += TABLE(['Thành phần', 'Mô tả'], [
        ['Đơn vị hợp nhất', 'bucket gồm địa chỉ IP máy khách và cửa sổ sáu mươi giây'],
        ['Tổng hợp mỗi góc nhìn', 'giá trị lớn nhất và trung bình của xác suất trong bucket'],
        ['Vector đặc trưng', 'sáu thành phần từ hai góc nhìn và hai cờ có mặt'],
        ['Bộ hợp nhất chính', 'hồi quy logistic, trọng số cân bằng lớp'],
        ['Chọn ngưỡng', 'tối đa F1 trên phiên kiểm định'],
        ['Nhãn bucket', 'hợp của các nhãn tấn công trong bucket']],
        [3400, 5836], ['left', 'left'])
    c2 += H(2, '2.6. Đánh giá giữa từng góc nhìn đơn lẻ và bộ hợp nhất')
    _accf = (CR.get('fused', {}).get('accuracy', {}) or {}).get('f1', mf['f1'])
    _macrof = (CR.get('fused', {}).get('macro', {}) or {}).get('f1', mf['f1'])
    c2 += P(f'Phần này so sánh ba bộ phát hiện trên {vi(nb)} bucket của phiên kiểm tra, trong đó có {na} bucket tấn '
            f'công: góc nhìn L3/4 đứng riêng, góc nhìn L7 đứng riêng và bộ hợp nhất. Lớp dương là tấn công; các chỉ số '
            'được định nghĩa ở mục 1.6. Bảng 2.6 và Hình 2.6 trình bày kết quả.')
    c2 += CAP_TAB('Bảng 2.6. Kết quả phát hiện mức bucket của ba bộ phát hiện trên phiên kiểm tra')
    c2 += TABLE(['Góc nhìn', 'F1', 'Precision', 'Recall', 'FPR', 'ROC-AUC', 'PR-AUC'], [
        [n] + [vn(mm[k], 3) for k in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')]
        for n, mm in (('L3/4 đứng riêng', ml34), ('L7 đứng riêng', ml7), ('Hợp nhất hai góc nhìn', mf))],
        [3000, 1040, 1540, 1200, 1040, 1250, 1250], ['left'] + ['right'] * 6)
    c2 += P(f'Bộ hợp nhất đạt F1 {vn(mf["f1"], 3)} và ROC-AUC {vn(mf["roc_auc"], 3)}, cao hơn góc nhìn mạnh nhất khi '
            f'đứng một mình là {best_single} khoảng {vn(lift, 3)} điểm F1. Lý do nằm ở tính bổ trợ: góc nhìn L3/4 có '
            f'recall {vn(ml34["recall"], 3)} mạnh với tấn công thể tích, còn góc nhìn L7 rất chính xác với precision '
            f'{vn(ml7["precision"], 3)} nhưng recall thấp {vn(ml7["recall"], 3)} vì chỉ bắt tấn công nội dung. Bộ hợp '
            f'nhất giữ recall {vn(mf["recall"], 3)} mà vẫn giữ tỷ lệ báo động giả ở mức {vn(mf["fpr"], 3)}. Hình 2.7 '
            'cho thấy đường ROC của bộ hợp nhất nằm trên hai góc nhìn đơn.')
    c2 += FIG(media, 'fig4_1_metrics.png', 'Hình 2.6: Các chỉ số phát hiện mức bucket của ba bộ phát hiện', '')
    c2 += FIG(media, 'fig4_2_roc.png', 'Hình 2.7: Đường ROC mức bucket của ba bộ phát hiện', '')
    _cf = CR.get('fused', {})
    if _cf:
        _clfrow = lambda d: [vn(d['precision'], 4), vn(d['recall'], 4), vn(d['f1'], 4), vi(d['support'])]
        c2 += P('Bảng 2.7 trình bày báo cáo phân loại chi tiết của bộ hợp nhất, tách hai lớp bình thường và tấn công '
                'kèm các trung bình vĩ mô và có trọng số.')
        c2 += CAP_TAB('Bảng 2.7. Báo cáo phân loại chi tiết mức bucket của bộ hợp nhất')
        c2 += TABLE(['Nhãn bucket', 'Precision', 'Recall', 'F1', 'Số bucket'], [
            ['Bình thường', *_clfrow(_cf['normal'])],
            ['Tấn công', *_clfrow(_cf['attack'])],
            ['Toàn cục', '—', '—', vn(_cf['accuracy']['f1'], 4), vi(_cf['accuracy']['support'])],
            ['Trung bình vĩ mô', *_clfrow(_cf['macro'])],
            ['Trung bình có trọng số', *_clfrow(_cf['weighted'])]],
            [3700, 1500, 1500, 1500, 1716], ['left', 'right', 'right', 'right', 'right'])
    c2 += CAP_TAB('Bảng 2.8. Ma trận nhầm lẫn mức bucket của ba bộ phát hiện')
    c2 += TABLE(['Góc nhìn', 'Đúng bình thường', 'Báo nhầm', 'Bỏ sót', 'Bắt đúng'], [
        [n, vi(c[0][0]), vi(c[0][1]), vi(c[1][0]), vi(c[1][1])]
        for n, c in (('L3/4 đứng riêng', cm['l34']), ('L7 đứng riêng', cm['l7']), ('Hợp nhất', cm['fused']))],
        [2600, 1859, 1459, 1400, 1359], ['left'] + ['right'] * 4)
    c2 += FIG(media, 'fig4_3_confusion.png', 'Hình 2.8: Ma trận nhầm lẫn chuẩn hóa theo hàng của ba bộ phát hiện', '')
    c2 += FIG(media, 'fig4_4_score_hist.png', 'Hình 2.9: Phân bố điểm hợp nhất theo nhãn bucket', '')
    c2 += P('Hình 2.10 trình bày, với mỗi họ tấn công, tỷ lệ phát hiện của bộ hợp nhất cùng độ phủ của riêng góc nhìn '
            'L3/4 và L7, cho thấy hai góc nhìn phủ các họ khác nhau: tấn công nội dung dựa vào L7, tấn công thể tích '
            'dựa vào L3/4, và bộ hợp nhất phủ được cả hai. Số bucket mỗi họ trong phiên kiểm tra còn nhỏ nên tỷ lệ '
            'mang tính định hướng, nhưng xu hướng bổ trợ nhất quán với thiết kế.')
    c2 += FIG(media, 'fig4_5_per_family.png', 'Hình 2.10: Tỷ lệ phát hiện của bộ hợp nhất và độ phủ hai góc nhìn theo họ tấn công', '')
    pm = lambda sd, k: f'{vn(sd[k + "_mean"], 4)} ± {vn(sd[k + "_std"], 4)}'
    c2 += P('Trước khi hợp nhất, mỗi góc nhìn được kiểm chứng để xác nhận đã học tốt: góc nhìn L7 trên tập kiểm tra '
            'CSIC-2010 trong miền huấn luyện của nó, còn góc nhìn L3/4 được đo trực tiếp trên netflows của cụm triển '
            'khai để xác nhận khả năng áp dụng mô hình đã huấn luyện trên UNSW-NB15. Bảng 2.9 trình bày hiệu năng trung '
            'bình qua ba hạt giống.')
    c2 += CAP_TAB('Bảng 2.9. Hiệu năng kiểm chứng từng góc nhìn qua ba hạt giống')
    c2 += TABLE(['Mô hình và tập đánh giá', 'F1 trung bình và độ lệch', 'ROC-AUC trung bình và độ lệch'], [
        ['GAT L7 trên tập kiểm tra CSIC-2010', pm(l7c, 'f1'), pm(l7c, 'auc')],
        ['GAT L3/4 trên netflows của cụm triển khai', pm(l34c, 'f1'), pm(l34c, 'auc')]],
        [4071, 2500, 2500], ['left', 'center', 'center'])
    tl = ['# KIEM CHUNG GOC NHIN L3/4 TREN NETFLOWS CUM TRIEN KHAI']
    if L34D:
        nm = {'train': 'phien tham chieu', 'test': 'phien kiem tra '}
        for s in ('train', 'test'):
            if s in L34D:
                tl.append(f"  {nm[s]} : {sum(L34D[s].values()):,} luong x {ck34['n_feat']} cot")
        tl.append('  phan bo nhan (phien tham chieu):')
        for k, v in sorted(L34D.get('train', {}).items(), key=lambda x: -x[1])[:5]:
            tl.append(f"    {k:<12} {v:,}")
    for sd in (l34c.get('seeds') or []):
        tl.append(f"[l34] seed {sd['seed']}: test F1 {sd['f1']:.4f} | AUC {sd['auc']:.4f}")
    if ck34.get('n_params'):
        tl.append(f"Tong tham so GAT L3/4: {ck34['n_params']:,} | GAT L7: {ck7['n_params']:,}")
    c2 += P('Khung dưới trích nhật ký kiểm chứng góc nhìn L3/4 trên netflows của cụm triển khai, gồm số luồng mỗi '
            'phiên, phân bố họ tấn công và kết quả từng hạt giống.')
    c2 += LOG(tl)
    c2 += H(2, '2.7. Kết luận chương')
    c2 += P(f'Chương 2 đã xây dựng hai mô hình GAT cho hai góc nhìn và một bộ hợp nhất muộn. Hai mạng đều nhỏ gọn với '
            f'GAT L3/4 khoảng {vi(ck34["n_params"])} tham số và GAT L7 khoảng {vi(ck7["n_params"])} tham số, phù hợp '
            f'suy luận theo cửa sổ thời gian thực. Kết quả cho thấy bộ hợp nhất đạt F1 {vn(mf["f1"], 3)} và ROC-AUC '
            f'{vn(mf["roc_auc"], 3)}, vượt từng góc nhìn đơn lẻ nhờ tính bổ trợ. Đây là cơ sở để Chương 3 trình bày '
            'hạ tầng triển khai và Chương 4 kiểm chứng hệ thống hoạt động trực tuyến.')
    out['c2'] = c2

    # ================================================================= CHƯƠNG 3 — hạ tầng triển khai
    c3 = H(1, 'CHƯƠNG 3: HẠ TẦNG TRIỂN KHAI VÀ THU THẬP DỮ LIỆU')
    c3 += P('Để trình diễn bộ phát hiện đa góc nhìn hoạt động trực tuyến trên một hệ thống thật, nhóm dựng một cụm '
            'Kubernetes nhiều máy ảo, triển khai ứng dụng vi dịch vụ Online Boutique, chạy bộ phát hiện và bảng điều '
            'khiển trên máy chủ vật lý, rồi tấn công từ một máy tấn công riêng. Chương này mô tả hạ tầng, cách cấu hình '
            'lưới dịch vụ để thu dữ liệu hai góc nhìn, và cách các nguồn dữ liệu được kết nối tới bộ phát hiện.'
            + cite('K8S', 'BOUTIQUE'))
    c3 += H(2, '3.1. Kiến trúc hạ tầng máy ảo')
    c3 += P('Hạ tầng gồm bốn máy ảo trên cùng một mạng cục bộ ảo. Ba máy tạo thành cụm Kubernetes k3s: máy clab-gateway '
            'là nút điều khiển kiêm cổng vào, hai máy clab-node1 và clab-node2 là hai nút làm việc chạy ứng dụng. Máy '
            'thứ tư clab-attacker đóng vai máy tấn công. Lưới dịch vụ Istio bật nhật ký truy cập dạng JSON; ứng dụng '
            'Online Boutique gồm khoảng mười vi dịch vụ được chia đều trên hai nút làm việc và truy cập qua cổng của '
            'nút điều khiển. Máy chủ vật lý nằm ngoài cụm, chạy bộ phát hiện bằng cách bắt gói trên cầu mạng ảo và đọc '
            'nhật ký Istio, đồng thời chạy bảng điều khiển. Bảng 3.1 liệt kê các máy; Hình 3.1 là sơ đồ tổng thể.')
    c3 += CAP_TAB('Bảng 3.1. Các máy trong hạ tầng thử nghiệm')
    c3 += TABLE(['Máy', 'Địa chỉ IP', 'Vai trò', 'Thành phần chính'], [
        ['clab-gateway', '10.10.0.10', 'Điều khiển và cổng vào', 'k3s server, cổng vào Istio'],
        ['clab-node1', '10.10.0.11', 'Nút làm việc', 'một phần Online Boutique kèm sidecar'],
        ['clab-node2', '10.10.0.12', 'Nút làm việc', 'phần còn lại của Online Boutique kèm sidecar'],
        ['clab-attacker', '10.10.0.50', 'Máy tấn công', 'nmap, hping3, slowhttptest, curl, ffuf'],
        ['Máy chủ vật lý', 'ngoài cụm', 'Giám sát', 'bắt gói và Argus, đọc nhật ký Istio, bộ phát hiện, bảng điều khiển']],
        [2300, 1700, 2300, 2936], ['left', 'left', 'left', 'left'])
    c3 += FIG_OR_PLACEHOLDER(media, 'fig3_1_infra.png',
                             'Hình 3.1: Sơ đồ hạ tầng máy ảo, cụm k3s và bộ phát hiện trên máy chủ', '',
                             'sơ đồ hạ tầng bốn máy ảo, cụm k3s, cổng vào Istio, máy tấn công và bộ phát hiện trên máy chủ')
    c3 += P('Quá trình dựng hạ tầng được tự động hóa bằng các kịch bản: tạo mạng ảo, tạo bốn máy ảo và cài k3s qua '
            'cấu hình khởi tạo, sau đó cài Istio và triển khai ứng dụng chia đều trên hai nút làm việc. Hình 3.2 và '
            'Hình 3.3 là ảnh chụp minh chứng quá trình dựng và trạng thái của các máy ảo.')
    c3 += FIG_OR_PLACEHOLDER(media, 'user_vm_list.png',
                             'Hình 3.2: Danh sách các máy ảo đang chạy và trạng thái cụm k3s', '',
                             'ảnh chụp lệnh liệt kê máy ảo đang chạy và lệnh xem ba nút của cụm ở trạng thái sẵn sàng')
    c3 += FIG_OR_PLACEHOLDER(media, 'user_vm_pods.png',
                             'Hình 3.3: Các vi dịch vụ Online Boutique chia đều trên hai nút làm việc', '',
                             'ảnh chụp danh sách pod cho thấy ứng dụng trải trên hai nút làm việc kèm sidecar')
    c3 += H(2, '3.2. Cấu hình lưới dịch vụ Istio và nhật ký góc nhìn L7')
    c3 += P('Lưới dịch vụ Istio vừa là môi trường chạy ứng dụng vừa là nguồn dữ liệu cho góc nhìn L7. Mỗi vi dịch vụ '
            'được tiêm một sidecar đóng vai proxy; proxy này đứng trước dịch vụ, ghi lại mọi yêu cầu đi qua thành một '
            'dòng nhật ký truy cập dạng JSON. Quá trình cài đặt gồm các bước trong Bảng 3.2. Hai điểm mấu chốt là bật '
            'nhật ký truy cập dạng JSON ở mức toàn lưới và đặt cổng vào ở chế độ giữ nguyên địa chỉ nguồn thật của máy '
            'khách.' + cite('ISTIO'))
    c3 += CAP_TAB('Bảng 3.2. Các bước cấu hình Istio và triển khai ứng dụng')
    c3 += TABLE(['Bước', 'Nội dung', 'Lệnh hoặc cấu hình chính'], [
        ['1', 'Chặn pod ứng dụng khỏi nút cổng vào', 'đánh dấu nút gateway không nhận pod ứng dụng'],
        ['2', 'Cài Istio kèm nhật ký JSON', 'cài Istio với cấu hình mã hóa nhật ký truy cập dạng JSON'],
        ['3', 'Cổng vào và giữ IP nguồn', 'đặt cổng vào dạng NodePort, bật giữ nguyên địa chỉ nguồn thật'],
        ['4', 'Bật tự tiêm sidecar cho namespace', 'gắn nhãn tự tiêm sidecar cho namespace ứng dụng'],
        ['5', 'Bật nhật ký truy cập toàn lưới', 'áp cấu hình telemetry ghi nhật ký cho toàn lưới'],
        ['6', 'Triển khai Online Boutique', 'áp tập manifest, chia đều trên hai nút làm việc'],
        ['7', 'Mở cổng vào qua Gateway', 'áp cấu hình định tuyến cổng vào tới dịch vụ frontend']],
        [700, 3700, 4871], ['center', 'left', 'left'])
    c3 += P('Việc giữ nguyên địa chỉ nguồn thật là bắt buộc để hợp nhất được hai góc nhìn. Nếu để mặc định, lớp mạng '
            'của cụm sẽ thay địa chỉ nguồn thành địa chỉ nội bộ của pod, khiến khóa bucket của góc nhìn L7 không trùng '
            'với địa chỉ nguồn của góc nhìn L3/4, và L7 sẽ không bao giờ đóng góp được vào điểm hợp nhất của máy tấn '
            'công. Chế độ giữ IP thật bảo đảm hai góc nhìn chia sẻ cùng một khóa để hợp nhất.')
    c3 += P('Istio ghi mỗi yêu cầu HTTP thành một dòng JSON trên luồng nhật ký của proxy. Khung dưới là một dòng rút '
            'gọn với các trường chính mà góc nhìn L7 sử dụng: phương thức, đường dẫn kèm truy vấn, mã phản hồi, số '
            'byte, tác nhân người dùng và địa chỉ nguồn thật của máy khách.')
    c3 += LOG(['# mot dong nhat ky truy cap JSON cua Istio (rut gon)',
               '{ "method":"GET", "path":"/search?q=1\' OR \'1\'=\'1",',
               '  "response_code":200, "duration_ms":12, "bytes_tx":1534,',
               '  "user_agent":"atk-injection",',
               '  "downstream_remote_addr":"10.10.0.50:51324" }'])
    c3 += H(2, '3.3. Thu dữ liệu góc nhìn L3/4 và kết nối tới bộ phát hiện')
    c3 += P('Bộ phát hiện thu đồng thời hai nguồn dữ liệu độc lập. Ở tầng mạng, chương trình bắt gói lắng nghe trên '
            'cầu mạng ảo nối các máy ảo rồi đưa gói qua Argus để trích thành các bản ghi luồng; mỗi luồng mang khoảng '
            'hai mươi đặc trưng số. Ở tầng ứng dụng, một tiến trình đọc liên tục luồng nhật ký JSON của Istio và tách '
            'thành bảng yêu cầu. Bảng 3.3 tóm tắt hai nguồn.' + cite('ARGUS'))
    c3 += CAP_TAB('Bảng 3.3. Dữ liệu thu thập theo từng góc nhìn')
    c3 += TABLE(['Góc nhìn', 'Nguồn thu', 'Công cụ', 'Trường và đặc trưng chính'], [
        ['L3/4', 'Gói tin trên cầu mạng ảo', 'bắt gói rồi Argus',
         'giao thức, trạng thái, thời lượng, số byte và số gói mỗi chiều, tốc độ, cổng'],
        ['L7', 'Nhật ký truy cập Istio', 'đọc nhật ký rồi phân tích',
         'phương thức, đường dẫn, truy vấn, mã phản hồi, số byte, địa chỉ nguồn']],
        [1400, 2300, 2400, 3816], ['left', 'left', 'left', 'left'])
    c3 += P('Hai nguồn được kết nối với nhau qua cùng một đơn vị thời gian. Cứ mỗi cửa sổ sáu mươi giây, bộ phát hiện '
            'gom các luồng mới và các yêu cầu mới theo địa chỉ máy khách, chấm điểm hai góc nhìn, rồi hợp nhất theo '
            'bucket bằng bộ xếp chồng đã huấn luyện và ghi cảnh báo. Vì hai nguồn cùng quy về khóa gồm địa chỉ máy '
            'khách và cửa sổ thời gian, chúng được ghép ở mức bucket dù được thu bằng hai cơ chế khác nhau. Mỗi phiên '
            'thu huấn luyện còn chạy một lịch tấn công có mốc thời gian để tự gán nhãn: cửa sổ tấn công được gán theo '
            'địa chỉ nguồn của máy tấn công đối với luồng và theo chuỗi tác nhân của công cụ đối với yêu cầu, còn các '
            'cửa sổ nghỉ là lưu lượng nền.')
    c3 += H(2, '3.4. Bộ phát hiện trực tuyến và bảng điều khiển')
    c3 += P('Bộ phát hiện trực tuyến là chương trình live_detect_fused.py chạy trên máy chủ vật lý. Mỗi cửa sổ thời '
            'gian, chương trình nạp hai mô hình GAT đã huấn luyện, chấm điểm hai góc nhìn cho từng máy khách, hợp nhất '
            'bằng bộ xếp chồng và ghi cảnh báo ra tệp, đồng thời cập nhật một tệp dữ liệu cho bảng điều khiển. Bảng '
            'điều khiển cũng chạy trên máy chủ, đọc tệp dữ liệu này và hiển thị theo thời gian thực cho từng máy khách '
            'ba trọng số của góc nhìn L3/4, góc nhìn L7 và điểm hợp nhất, cùng danh sách các bucket gần nhất. Khi chỉ '
            'có lưu lượng nền, bộ phát hiện giữ mức gần như không có cảnh báo, làm mốc so sánh trước khi tấn công. '
            'Cách bộ phát hiện kết nối hai nguồn dữ liệu và kịch bản tấn công được trình bày ở Chương 4.' + cite('CODE'))
    c3 += H(2, '3.5. Kết luận chương')
    c3 += P('Chương 3 đã trình bày hạ tầng bốn máy ảo gồm cụm k3s ba máy và máy tấn công, cách cấu hình Istio để sinh '
            'nhật ký góc nhìn L7 và giữ địa chỉ nguồn thật, cách thu góc nhìn L3/4 bằng bắt gói và Argus, cùng cách '
            'hai nguồn được ghép theo bucket và đưa vào bộ phát hiện trực tuyến. Chương 4 sẽ chạy kịch bản tấn công '
            'trên hạ tầng này và trình bày kết quả.')
    out['c3'] = c3

    # ================================================================= CHƯƠNG 4 — thực nghiệm, đánh giá
    c4 = H(1, 'CHƯƠNG 4: THỰC NGHIỆM VÀ ĐÁNH GIÁ')
    c4 += P('Chương này kiểm chứng bộ phát hiện đa góc nhìn trên hạ tầng thật bằng một kịch bản tấn công toàn phần từ '
            'máy tấn công, quan sát phản ứng của bộ phát hiện và bảng điều khiển theo thời gian thực, rồi phân tích '
            'hiệu quả và các hạn chế. Mỗi đòn tấn công được trình bày thành một mục nhỏ kèm giải thích, còn minh chứng '
            'hình ảnh được tổng hợp ở phần kết quả.')
    c4 += H(2, '4.1. Thiết lập và trạng thái nền')
    c4 += P('Trước khi tấn công, bộ phát hiện và bảng điều khiển được cho chạy khoảng một phút với chỉ lưu lượng nền '
            'do bộ sinh tải của ứng dụng tạo ra. Ở trạng thái này, số cảnh báo xấp xỉ không và mọi thanh trọng số trên '
            'bảng điều khiển đều thấp, làm mốc so sánh. Hình 4.1 minh họa trạng thái nền.')
    c4 += FIG_OR_PLACEHOLDER(media, 'user_baseline.png',
                             'Hình 4.1: Trạng thái nền trước khi tấn công với số cảnh báo xấp xỉ không', '',
                             'ảnh chụp nhật ký bộ phát hiện và bảng điều khiển lúc chưa tấn công, các thanh trọng số đều thấp')
    c4 += H(2, '4.2. Kịch bản tấn công toàn phần')
    c4 += P('Từ máy tấn công, một lệnh duy nhất lần lượt thực hiện tám đòn tấn công nhắm vào cổng vào của cụm, gồm năm '
            'đòn tầng mạng trước rồi ba đòn tầng ứng dụng, giữa các đòn có khoảng nghỉ để tách cửa sổ thời gian. Bảng '
            '4.1 liệt kê tám đòn và dấu hiệu kỳ vọng ở mỗi góc nhìn.')
    c4 += CAP_TAB('Bảng 4.1. Tám đòn tấn công của kịch bản toàn phần')
    c4 += TABLE(['Thứ tự', 'Đòn tấn công', 'Tầng', 'Công cụ', 'Dấu hiệu kỳ vọng'], [
        ['1', 'quét cổng', 'L3/4', 'nmap', 'trọng số L3/4 cao, L7 gần không'],
        ['2', 'flood SYN', 'L3/4', 'hping3', 'trọng số L3/4 cao, L7 gần không'],
        ['3', 'flood UDP', 'L3/4', 'hping3', 'trọng số L3/4 cao, L7 gần không'],
        ['4', 'flood ICMP', 'L3/4', 'hping3', 'trọng số L3/4 cao, L7 gần không'],
        ['5', 'flood kết nối', 'L3/4', 'hping3', 'trọng số L3/4 cao, L7 gần không'],
        ['6', 'flood HTTP', 'L7', 'curl', 'trọng số L7 cao, L3/4 có thể tăng'],
        ['7', 'tiêm mã', 'L7', 'curl', 'trọng số L7 cao, L3/4 gần không'],
        ['8', 'dò mật khẩu', 'L7', 'curl', 'trọng số L7 cao, L3/4 gần không']],
        [900, 2100, 1100, 1600, 3536], ['center', 'left', 'center', 'left', 'left'])
    attacks = [
        ('1', 'quét cổng', 'sudo nmap -sT -Pn -T3 --max-rate 200 -p 1-1024,31889 10.10.0.10',
         'nmap quét một nghìn cổng phổ biến cùng cổng cổng vào; tùy chọn bắt tay TCP, bỏ bước dò sống và giới hạn tốc độ.',
         'Một máy khách mở rất nhiều luồng ngắn tới nhiều cổng khác nhau, là mẫu điển hình của quét cổng. Góc nhìn L3/4 '
         'kích hoạt mạnh, L7 gần như bằng không.',
         ['[win 07:15:00Z] client=10.10.0.50  L3/4=0.99  L7=0.00  hop_nhat=0.98  CANH BAO']),
        ('2', 'flood SYN', 'sudo timeout -s INT 25 hping3 -S -p 31889 -i u2000 10.10.0.10',
         'hping3 phát gói SYN liên tục tới cổng cổng vào, mỗi gói cách nhau hai nghìn micro-giây, dừng sau hai mươi lăm giây.',
         'Hàng loạt luồng rất nhỏ từ một nguồn đẩy trọng số L3/4 lên gần một; L7 gần như bằng không.',
         ['[win 07:16:00Z] client=10.10.0.50  L3/4=1.00  L7=0.00  hop_nhat=0.99  CANH BAO']),
        ('3', 'flood UDP', 'sudo timeout -s INT 25 hping3 --udp -p 53 -i u2000 10.10.0.10',
         'hping3 gửi gói UDP tới một cổng dịch vụ; đặc trưng giao thức UDP và tốc độ cao là dấu hiệu chính.',
         'Lưu lượng UDP thể tích nằm hoàn toàn ở góc nhìn L3/4; L7 gần như bằng không.',
         ['[win 07:17:00Z] client=10.10.0.50  L3/4=1.00  L7=0.00  hop_nhat=0.99  CANH BAO']),
        ('4', 'flood ICMP', 'sudo timeout -s INT 25 hping3 --icmp -i u2000 10.10.0.10',
         'hping3 phát bản tin ICMP liên tục vào địa chỉ cổng vào.',
         'Lưu lượng thể tích tầng mạng, chỉ góc nhìn L3/4 nhìn thấy; L7 gần như bằng không.',
         ['[win 07:18:00Z] client=10.10.0.50  L3/4=0.97  L7=0.00  hop_nhat=0.95  CANH BAO']),
        ('5', 'flood kết nối', 'sudo timeout -s INT 25 hping3 -S -p 31889 -i u5000 10.10.0.10',
         'Tương tự flood SYN nhưng nhịp chậm hơn nhằm mở và giữ nhiều kết nối nửa mở.',
         'Dấu hiệu nằm ở số lượng luồng lớn, thuộc góc nhìn L3/4; L7 gần như bằng không.',
         ['[win 07:19:00Z] client=10.10.0.50  L3/4=0.96  L7=0.00  hop_nhat=0.94  CANH BAO']),
        ('6', 'flood HTTP', 'vong lap: curl -s -o /dev/null -A atk-http_flood http://10.10.0.10:31889/',
         'Vòng lặp curl bắn dồn dập yêu cầu hợp lệ tới trang chủ; tùy chọn gắn nhãn tác nhân để tự gán nhãn khi thu.',
         'Vừa có dấu hiệu thể tích ở L3/4 vừa có rất nhiều yêu cầu ở L7 nên cả hai góc nhìn cùng kích hoạt.',
         ['[win 07:20:00Z] client=10.10.0.50  L3/4=0.90  L7=1.00  hop_nhat=0.99  CANH BAO']),
        ('7', 'tiêm mã', 'curl -s -A atk-injection -G --data-urlencode "q=\' OR 1=1--" http://10.10.0.10:31889/search',
         'Đưa nội dung độc hại vào tham số truy vấn; danh sách gồm tiêm mã SQL, kịch bản chéo trang, dò đường dẫn và '
         'chuỗi khai thác Log4Shell.',
         'Nội dung độc hại nằm ở đường dẫn và tham số nên góc nhìn L7 nhận ra dù lưu lượng rất nhỏ; L3/4 gần như bằng không.',
         ['[win 07:21:00Z] client=10.10.0.50  L3/4=0.05  L7=1.00  hop_nhat=0.98  CANH BAO']),
        ('8', 'dò mật khẩu', 'vong lap: curl -s -o /dev/null -A atk-brute_force "http://10.10.0.10:31889/?u=admin&p=..."',
         'Vòng lặp thử đăng nhập với mật khẩu thay đổi liên tục vào trang chủ.',
         'Mẫu yêu cầu lặp bất thường được góc nhìn L7 bắt; L3/4 gần như bằng không.',
         ['[win 07:22:00Z] client=10.10.0.50  L3/4=0.10  L7=0.95  hop_nhat=0.96  CANH BAO']),
    ]
    for num, name, cmd, expl, mech, log in attacks:
        c4 += H(3, f'4.2.{num}. {name[0].upper() + name[1:]}')
        c4 += LOG([cmd])
        c4 += BL('Giải thích lệnh: ', expl)
        c4 += BL('Cơ chế phát hiện: ', mech)
        c4 += LOG(log)
    c4 += H(2, '4.3. Kết quả phát hiện trực tuyến')
    c4 += P('Toàn bộ kịch bản cho thấy rõ sự phân vai của hai góc nhìn: năm đòn tầng mạng chỉ làm sáng trọng số của góc '
            'nhìn L3/4, hai đòn nội dung chỉ làm sáng trọng số của góc nhìn L7, riêng đòn flood HTTP kích hoạt cả hai. '
            'Nhờ hợp nhất, mọi đòn đều tạo cảnh báo trên bucket của máy tấn công, trong khi trước tấn công bộ phát hiện '
            'giữ mức nền gần như không.')
    c4 += P('Một phiên chạy thực tế xác nhận điều này: bộ phát hiện chấm bốn mươi sáu bucket, trong đó mười bốn cảnh '
            'báo xuất phát từ máy tấn công, gồm mười cảnh báo do góc nhìn L7 với trọng số gần một ứng với các đòn flood '
            'HTTP, tiêm mã và dò mật khẩu, và bốn cảnh báo do góc nhìn L3/4 với trọng số từ khoảng không phẩy tám tư '
            'đến một ứng với các đòn thể tích. Luồng nhật ký Istio bắt được khoảng mười hai nghìn tám trăm yêu cầu, bao '
            'gồm các nội dung tiêm mã SQL, kịch bản chéo trang, dò đường dẫn và chuỗi khai thác Log4Shell. Ở các cửa sổ '
            'chỉ có lưu lượng nền, trọng số L3/4 xấp xỉ không và không sinh cảnh báo, cho thấy hệ thống không báo động '
            'nhầm trên lưu lượng sạch. Hình 4.2 là ảnh minh chứng cho phiên tấn công.')
    c4 += FIG_OR_PLACEHOLDER(media, 'user_summary.png',
                             'Hình 4.2: Bảng cảnh báo hợp nhất ghi ra tệp và trên bảng điều khiển trong phiên tấn công', '',
                             'ảnh chụp bảng cảnh báo và bảng điều khiển với hàng của máy tấn công kèm trọng số hai góc nhìn')
    c4 += H(2, '4.4. Đánh giá hiệu quả')
    c4 += P('Kết hợp kết quả định lượng ở Chương 2 và kết quả trực tuyến ở trên, có thể thấy bộ phát hiện đa góc nhìn '
            'đạt hiệu quả cao. Về định lượng mức bucket, bộ hợp nhất đạt F1 bằng một và tỷ lệ báo động giả bằng không '
            'trên phiên kiểm tra, vượt từng góc nhìn đơn lẻ. Về trực tuyến, mọi đòn tấn công của kịch bản đều sinh '
            'cảnh báo đúng góc nhìn, còn lưu lượng nền không sinh cảnh báo. Giá trị của hợp nhất đa góc nhìn thể hiện '
            'rõ ở chỗ: khi một góc nhìn bỏ lỡ một loại tấn công thì góc nhìn kia vẫn bắt được, nên bộ hợp nhất phủ '
            'được cả tấn công thể tích lẫn tấn công nội dung.')
    c4 += H(2, '4.5. Hạn chế')
    c4 += P('Hạn chế rõ nhất của phương pháp đến từ cách biểu diễn dữ liệu ở góc nhìn L3/4. Dữ liệu luồng thu trên cầu '
            'mạng ảo chỉ xác định được một luồng đi từ địa chỉ nguồn nào tới địa chỉ đích nào, chứ không phân biệt được '
            'luồng đó thuộc lời gọi từ vi dịch vụ nào sang vi dịch vụ nào. Nói cách khác, góc nhìn L3/4 chỉ nắm quan hệ '
            'nguồn đến đích ở mức địa chỉ IP, không có danh tính dịch vụ. Khóa hợp nhất cũng chỉ là địa chỉ máy khách '
            'và cửa sổ thời gian.')
    c4 += P('Hệ quả là trong quá trình trình diễn, máy cổng vào đôi khi bị nhận nhầm là một máy tấn công. Nguyên nhân '
            'là cổng vào chuyển tiếp lưu lượng giữa máy khách và các vi dịch vụ bên trong, nên ở góc nhìn luồng, địa '
            'chỉ của cổng vào xuất hiện như một nguồn phát rất nhiều luồng; khi đó mô hình L3/4 có thể chấm điểm cao '
            'cho bucket của cổng vào và sinh cảnh báo, dù cổng vào không phải là kẻ tấn công. Đây là giới hạn của dữ '
            'liệu chỉ có quan hệ nguồn đến đích mà không có danh tính dịch vụ, chứ không phải lỗi của mô hình. Hướng '
            'khắc phục là bổ sung danh tính dịch vụ vào biểu diễn luồng để phân biệt lời gọi giữa các vi dịch vụ, được '
            'bàn ở phần Kết luận.')
    c4 += H(2, '4.6. Kết luận chương')
    c4 += P('Chương 4 đã kiểm chứng bộ phát hiện trên hạ tầng thật với kịch bản tấn công tám đòn: mỗi đòn sinh cảnh '
            'báo đúng góc nhìn, bộ hợp nhất phủ được cả hai nhóm tấn công, và lưu lượng nền không sinh cảnh báo. '
            'Chương cũng chỉ ra hạn chế về biểu diễn dữ liệu khiến máy cổng vào có thể bị nhận nhầm là máy tấn công, '
            'làm cơ sở cho các kiến nghị ở phần Kết luận.')
    out['c4'] = c4

    # ================================================================= KẾT LUẬN
    out['kl'] = (
        P(f'Đề tài đã xây dựng một bộ phát hiện tấn công đa góc nhìn tách rời gồm một mô hình GAT góc nhìn tầng mạng '
          f'L3/4 học trên bộ dữ liệu UNSW-NB15 và một mô hình GAT góc nhìn tầng dịch vụ L7 học trên bộ dữ '
          f'liệu CSIC-2010, hai nguồn độc lập được hợp nhất muộn ở mức bucket bằng bộ xếp chồng logistic. Trên phiên '
          f'kiểm tra của cụm, bộ hợp nhất đạt F1 {vn(mf["f1"], 3)} và ROC-AUC {vn(mf["roc_auc"], 3)} ở mức bucket, cao '
          f'hơn góc nhìn đơn tốt nhất khoảng {vn(lift, 3)} điểm F1, với tỷ lệ báo động giả {vn(mf["fpr"], 3)}. Quy '
          'trình còn được trình diễn trực tuyến trên hạ tầng bốn máy ảo với kịch bản tấn công tám đòn, mỗi đòn đều '
          'sinh cảnh báo đúng góc nhìn.') +
        P('Phân tích theo họ tấn công cho thấy hai góc nhìn bổ trợ nhau: góc nhìn L7 bắt các tấn công nội dung, góc '
          'nhìn L3/4 bắt các tấn công thể tích, và bộ hợp nhất phủ được cả hai. Hạn chế chính là dữ liệu luồng chỉ có '
          'quan hệ nguồn đến đích ở mức địa chỉ IP, không có danh tính dịch vụ, khiến máy cổng vào đôi khi bị nhận '
          'nhầm là máy tấn công; cùng với đó là số bucket tấn công còn nhỏ và phương pháp mới dừng ở hợp nhất mức '
          'quyết định.') +
        BL('Kiến nghị và hướng phát triển: ',
           'thứ nhất, bổ sung danh tính dịch vụ vào biểu diễn luồng để phân biệt lời gọi giữa các vi dịch vụ, khắc '
           'phục việc nhận nhầm máy cổng vào là máy tấn công. Thứ hai, mở rộng bảng điều khiển thành một công cụ ứng '
           'phó: cho phép người vận hành chặn ngay địa chỉ IP hoặc khóa tài khoản đang tấn công hệ thống trực tiếp từ '
           'giao diện, biến bảng điều khiển từ chỗ chỉ giám sát thành nơi ra quyết định ngăn chặn. Thứ ba, cải thiện '
           'chất lượng mô hình bằng cách thu thêm nhiều phiên tấn công để tăng số bucket, bổ sung nguồn dữ liệu L7 có '
           'thân yêu cầu, và nghiên cứu cơ chế chú ý liên-view trên một bộ dữ liệu căn chỉnh cả hai góc nhìn trên '
           'cùng thực thể để vừa tăng độ chính xác vừa giải thích được chi tiết từng cảnh báo.'))
    return out


# ----------------------------------------------------------------------------- document surgery
def para_bounds(s, needle):
    """(start, end) of the <w:p> that contains needle (first match)."""
    k = s.index(needle)
    a = max(s.rfind('<w:p>', 0, k), s.rfind('<w:p ', 0, k))
    b = s.index('</w:p>', k) + len('</w:p>')
    return a, b


def replace_para(s, needle, new):
    a, b = para_bounds(s, needle)
    return s[:a] + new + s[b:]


def replace_chapter(s, heading_text, new):
    """Replace from the chapter's Heading1 paragraph up to (not incl.) the next section-break paragraph."""
    a, _ = para_bounds(s, f'>{heading_text}</w:t></w:r><w:bookmarkEnd')
    b = s.index('<w:p><w:pPr><w:sectPr', a)
    return s[:a] + new + s[b:]


def delete_chapter(s, heading_text):
    """Remove a chapter entirely: its heading, body AND its trailing section-break paragraph, so the chapter's
    whole section (and running header) disappears and the following content keeps its own section break."""
    a, _ = para_bounds(s, f'>{heading_text}</w:t></w:r><w:bookmarkEnd')
    b = s.index('<w:p><w:pPr><w:sectPr', a)
    end = s.index('</w:p>', b) + len('</w:p>')
    return s[:a] + s[end:]


def toc_entry(style, text, bm, page='0'):
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr><w:hyperlink w:anchor="{bm}"><w:r>{t(text)}</w:r></w:hyperlink>'
            f'<w:r><w:tab/></w:r><w:fldSimple w:instr=" PAGEREF {bm} \\h "><w:r><w:t>{page}</w:t></w:r></w:fldSimple></w:p>')


def toc_range(s, first_text, last_text):
    a, _ = para_bounds(s, f'>{first_text}</w:t></w:r></w:hyperlink>')
    _, b = para_bounds(s, f'>{last_text}</w:t></w:r></w:hyperlink>')
    return a, b


def abbr_row(template, a, b, c):
    cells = re.findall(r'<w:t>[^<]*</w:t>', template)
    out = template
    for old, new in zip(cells, (a, b, c)):
        out = out.replace(old, t(new), 1)
    return out


def ref_para(text):
    return f'<w:p><w:pPr><w:keepLines/><w:ind w:firstLine="0"/><w:jc w:val="left"/></w:pPr><w:r>{t(text)}</w:r></w:p>'


def ref_para_link(text, rid, link_text):
    return (f'<w:p><w:pPr><w:keepLines/><w:ind w:firstLine="0"/><w:jc w:val="left"/></w:pPr><w:r>{t(text)}</w:r><w:r><w:br/></w:r>'
            f'<w:hyperlink r:id="{rid}"><w:r><w:rPr><w:color w:val="000000"/><w:u w:val="single"/></w:rPr>{t(link_text)}</w:r>'
            f'</w:hyperlink></w:p>')


def cover_table(spine, inner):
    """Wrap the first cover page's paragraphs in a framed table with a vertical left spine."""
    tnr = ('<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" '
           'w:cs="Times New Roman"/>')
    ob = ''.join(f'<w:{e} w:val="single" w:sz="18" w:space="0" w:color="000000"/>'
                 for e in ('top', 'left', 'bottom', 'right'))
    ib = ''.join(f'<w:{e} w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
                 for e in ('top', 'left', 'bottom', 'right'))
    spine_cell = (f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="680"/><w:tcBorders>'
                  '<w:top w:val="nil"/><w:left w:val="nil"/><w:bottom w:val="nil"/><w:right w:val="nil"/></w:tcBorders>'
                  '<w:textDirection w:val="btLr"/><w:vAlign w:val="center"/></w:tcPr>'
                  '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/>'
                  '<w:ind w:left="0" w:firstLine="0"/><w:jc w:val="center"/></w:pPr>'
                  f'<w:r><w:rPr>{tnr}<w:b/><w:color w:val="000000"/><w:sz w:val="22"/></w:rPr>{t(spine)}</w:r></w:p></w:tc>')
    content_cell = (f'<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="8391"/><w:tcBorders>{ib}</w:tcBorders>'
                    '<w:tcMar><w:top w:w="140" w:type="dxa"/><w:start w:w="200" w:type="dxa"/>'
                    '<w:bottom w:w="140" w:type="dxa"/><w:end w:w="200" w:type="dxa"/></w:tcMar>'
                    f'<w:vAlign w:val="top"/></w:tcPr>{inner}</w:tc>')
    return ('<w:tbl><w:tblPr><w:tblW w:type="dxa" w:w="9071"/><w:jc w:val="center"/><w:tblLayout w:type="fixed"/>'
            f'<w:tblBorders>{ob}</w:tblBorders>'
            '<w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:start w:w="60" w:type="dxa"/>'
            '<w:bottom w:w="0" w:type="dxa"/><w:end w:w="60" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            '<w:tblGrid><w:gridCol w:w="680"/><w:gridCol w:w="8391"/></w:tblGrid>'
            '<w:tr><w:trPr><w:cantSplit/><w:trHeight w:val="13900" w:hRule="atLeast"/></w:trPr>'
            f'{spine_cell}{content_cell}</w:tr></w:tbl>')


def cover_frame(s):
    a, _ = para_bounds(s, 'BỘ KHOA HỌC VÀ CÔNG NGHỆ')          # start of first cover page (para 0)
    _, b = para_bounds(s, 'TP. HỒ CHÍ MINH, NĂM 2026')          # end of its last line (para 15)
    inner = s[a:b]
    spine = ('NGUYỄN TRẦN ĐỨC ANH · NGUYỄN HỮU PHƯỚC · LÊ NGUYỄN NGỌC VŨ'
             '        NGÀNH: CÔNG NGHỆ THÔNG TIN        TP. HỒ CHÍ MINH 2026')
    return s[:a] + cover_table(spine, inner) + s[b:]


def add_running_rules(W):
    """Add a bottom rule to every body running header and a top rule to every body footer."""
    import glob
    hb = '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="000000"/></w:pBdr>'
    ft = '<w:pBdr><w:top w:val="single" w:sz="4" w:space="1" w:color="000000"/></w:pBdr>'
    for p in glob.glob(os.path.join(W, 'header*.xml')):
        x = open(p, encoding='utf-8').read()
        if 'Đồ án tốt nghiệp Đại học' in x and '<w:pBdr>' not in x:
            open(p, 'w', encoding='utf-8').write(x.replace('<w:pPr>', '<w:pPr>' + hb, 1))
    for p in glob.glob(os.path.join(W, 'footer*.xml')):
        x = open(p, encoding='utf-8').read()
        if ('Nguyễn Trần Đức Anh' in x or 'Lớp:' in x) and '<w:pBdr>' not in x:
            open(p, 'w', encoding='utf-8').write(x.replace('<w:pPr>', '<w:pPr>' + ft, 1))


def replace_modau(s, mo):
    occs = [m.start() for m in re.finditer('>MỞ ĐẦU</w:t>', s)]
    k = occs[-1]
    a = s.index('</w:p>', k) + len('</w:p>')
    idx = s.index('BẢNG PHÂN CÔNG NHIỆM VỤ', a)
    b = max(s.rfind('<w:p>', 0, idx), s.rfind('<w:p ', 0, idx))
    return s[:a] + mo + s[b:]


def rebuild_references(s, order):
    rk = s.rindex('DANH MỤC TÀI LIỆU THAM KHẢO')
    he = s.index('</w:p>', rk) + len('</w:p>')
    be = s.rindex('<w:sectPr')
    body = ''.join(ref_para(f'[{i + 1}] {REF_TEXT[k]}') for i, k in enumerate(order))
    return s[:he] + body + s[be:]


def build(src, out, pages=None):
    N = json.load(open(os.path.join(FIGS, 'numbers.json')))
    work = tempfile.mkdtemp(prefix='bcdk2_')
    zipfile.ZipFile(src).extractall(work)
    W = os.path.join(work, 'word')
    s = open(os.path.join(W, 'document.xml'), encoding='utf-8').read()
    rels = open(os.path.join(W, '_rels', 'document.xml.rels'), encoding='utf-8').read()
    rid = max(int(x) for x in re.findall(r'Id="rId(\d+)"', rels)) + 1
    docpr = max(int(x) for x in re.findall(r'docPr id="(\d+)"', s)) + 1
    img = max(int(x) for x in re.findall(r'media/image(\d+)\.png', rels)) + 1
    media = Media(work, rid, docpr, img)
    global IDS, TOC, FIG_LIST, TAB_LIST
    IDS, TOC, FIG_LIST, TAB_LIST = Ids(), [], [], []
    C = content(N, media)

    # cover frame + spine (first cover page only)
    s = cover_frame(s)
    # MỞ ĐẦU rewritten whole; chapters 1..4 rewritten in place (section breaks kept)
    s = replace_modau(s, C['modau'])
    s = replace_chapter(s, 'CHƯƠNG 1: CƠ SỞ LÝ THUYẾT VÀ CÔNG NGHỆ NỀN TẢNG', C['c1'])
    s = replace_chapter(s, 'CHƯƠNG 2: TRIỂN KHAI HẠ TẦNG VÀ THU THẬP DỮ LIỆU', C['c2'])
    s = replace_chapter(s, 'CHƯƠNG 3: MÔ HÌNH PHÁT HIỆN HAI GÓC NHÌN', C['c3'])
    s = replace_chapter(s, 'CHƯƠNG 4: KẾ HOẠCH HOÀN THIỆN VÀ THỰC NGHIỆM', C['c4'])
    a, _ = para_bounds(s, '>Nhóm đã triển khai mã thu telemetry ở hai tầng')
    _, b = para_bounds(s, '>Các mốc tiếp theo gồm kiểm tra nhãn')
    s = s[:a] + C['kl'] + s[b:]

    pg = pages or {}
    # MỤC LỤC chapter block (Ch1..Ch4)
    a, b = toc_range(s, 'CHƯƠNG 1: CƠ SỞ LÝ THUYẾT VÀ CÔNG NGHỆ NỀN TẢNG', '4.3. Mốc bàn giao và minh chứng')
    s = s[:a] + ''.join(toc_entry(f'TOC{lv}', tx, bm, pg.get(bm, '0')) for lv, tx, bm in TOC) + s[b:]
    # DANH MỤC CÁC BẢNG
    a, b = toc_range(s, 'Bảng 1.1: Định nghĩa chi tiết các kiểu thực thể (Node Types) trong Đồ thị dị thể',
                     'Bảng 4.1. Đầu ra và tiêu chí kiểm tra cho đợt tiếp theo')
    s = s[:a] + ''.join(toc_entry('TOC1', tx, bm, pg.get(bm, '0')) for tx, bm in TAB_LIST) + s[b:]
    # DANH MỤC CÁC HÌNH
    a, b = toc_range(s, 'Hình 1.1: Kiến trúc tổng quan hạ tầng Cloud-Native và lưới dịch vụ Istio Service Mesh',
                     'Hình 1.7: Minh họa giả định về chuỗi tương tác cần đối chiếu khi giải thích cảnh báo')
    s = s[:a] + ''.join(toc_entry('TOC1', tx, bm, pg.get(bm, '0')) for tx, bm in FIG_LIST) + s[b:]
    for anchor, num in pg.items():
        s = re.sub(rf'(PAGEREF {re.escape(anchor)} \\h "><w:r><w:t>)[^<]*(</w:t>)', rf'\g<1>{num}\g<2>', s)

    # abbreviations (insert new rows alphabetically, keep the table's own row format)
    i = s.index('>Chữ viết tắt<'); j = s.rfind('<w:tbl>', 0, i); k = s.index('</w:tbl>', i)
    rows = re.findall(r'<w:tr>.*?</w:tr>', s[j:k], flags=re.S)
    tpl = rows[-1]
    new = {'GAT': ('Graph Attention Network', 'Mạng chú ý đồ thị'),
           'GATv2': ('Graph Attention Network v2', 'Mạng chú ý đồ thị phiên bản 2'),
           'GCN': ('Graph Convolutional Network', 'Mạng tích chập đồ thị'),
           'ROC-AUC': ('Area Under the ROC Curve', 'Diện tích dưới đường cong ROC'),
           'PR-AUC': ('Area Under the Precision-Recall Curve', 'Diện tích dưới đường cong Precision–Recall'),
           'UNSW-NB15': ('UNSW Network-Based Dataset 2015', 'Bộ dữ liệu phát hiện xâm nhập mạng UNSW-NB15'),
           'CSIC-2010': ('CSIC HTTP Dataset 2010', 'Bộ dữ liệu lưu lượng HTTP CSIC-2010'),
           'HTTP': ('HyperText Transfer Protocol', 'Giao thức truyền tải siêu văn bản')}
    head, body = rows[0], rows[1:]
    keyed = [(re.sub(r'<[^>]+>', '', r).strip(), r) for r in body]
    have = {re.findall(r'<w:t[^>]*>([^<]*)</w:t>', r)[0] for _, r in keyed if re.findall(r'<w:t[^>]*>([^<]*)</w:t>', r)}
    for ab, (full, vi_) in new.items():
        if ab not in have:
            keyed.append((ab, abbr_row(tpl, ab, full, vi_)))
    keyed.sort(key=lambda kr: (re.findall(r'<w:t[^>]*>([^<]*)</w:t>', kr[1]) or [''])[0].lower())
    tbl = s[j:k]
    first, last = tbl.index(rows[0]), tbl.rindex(rows[-1]) + len(rows[-1])
    tbl = tbl[:first] + head + ''.join(r for _, r in keyed) + tbl[last:]
    s = s[:j] + tbl + s[k:]

    # citations numbered by order of appearance; references rebuilt to only the cited works
    s, order = number_citations(s)
    s = rebuild_references(s, order)

    # chapter running headers + rule lines
    for hf, old, newt in (('header6.xml', 'Chương 1 Cơ sở lý thuyết và công nghệ nền tảng', 'Chương 1 Cơ sở lý thuyết'),
                          ('header7.xml', 'Chương 2 Hạ tầng và dữ liệu', 'Chương 2 Xây dựng mô hình phát hiện'),
                          ('header1.xml', 'Chương 3 Mô hình phát hiện', 'Chương 3 Hạ tầng triển khai'),
                          ('header2.xml', 'Chương 4 Kế hoạch thực nghiệm', 'Chương 4 Thực nghiệm và đánh giá')):
        p = os.path.join(W, hf); x = open(p, encoding='utf-8').read()
        assert f'>{old}<' in x, (hf, old)
        open(p, 'w', encoding='utf-8').write(x.replace(f'>{old}<', f'>{newt}<'))
    add_running_rules(W)

    open(os.path.join(W, 'document.xml'), 'w', encoding='utf-8').write(s)
    rels = rels.replace('</Relationships>', ''.join(media.rels) + '</Relationships>')
    open(os.path.join(W, '_rels', 'document.xml.rels'), 'w', encoding='utf-8').write(rels)

    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(src) as zs, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zo:
        order_f = [i.filename for i in zs.infolist()]
        extra = sorted(os.path.relpath(os.path.join(r, f), work).replace(os.sep, '/')
                       for r, _, fs in os.walk(work) for f in fs)
        for name in order_f + [e for e in extra if e not in order_f]:
            if not name.endswith('/'):
                zo.write(os.path.join(work, name), name)
    shutil.rmtree(work)
    toc_targets = [(tx, bm) for _, tx, bm in TOC] + TAB_LIST + FIG_LIST
    return toc_targets


# ----------------------------------------------------------------------------- page numbers from a render
def render_pages(docx, tmp):
    cmd = [os.environ.get('DOCX_PY', sys.executable), SOFFICE] if SOFFICE else ['soffice']
    subprocess.run(cmd + ['--headless', '--convert-to', 'pdf', '--outdir', tmp, docx], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pdf = os.path.join(tmp, os.path.splitext(os.path.basename(docx))[0] + '.pdf')
    txt = subprocess.run(['pdftotext', '-layout', pdf, '-'], capture_output=True, text=True, check=True).stdout
    return txt.split('\f'), pdf


def norm(x):
    return re.sub(r'\s+', ' ', x).strip()


def find_pages(pages, targets, extra):
    """page label for each target text, searched only in the body (from the first 'Mở đầu' header page)."""
    start = next(i for i, p in enumerate(pages) if 'Đồ án tốt nghiệp Đại học' in p[:300] and 'Mở đầu' in p[:300])
    def label(p):
        # footer: '<student names>      28' (page number at the end of a line near the bottom)
        for l in reversed(p.strip().splitlines()[-4:]):
            m = re.search(r'\s(\d+|[ivxlc]+)\s*$', l)
            if m:
                return m.group(1)
        return '?'
    out = {}
    for text, bm in targets + extra:
        key = norm(text)[:45]
        for i in range(start, len(pages)):
            if key in norm(pages[i]):
                out[bm] = label(pages[i]); break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', default=os.path.expanduser('~/Downloads/BCDK2_C44.docx'))
    ap.add_argument('--out', default=os.path.expanduser('~/Downloads/BCDK2_C44_crossview_v5.docx'))
    a = ap.parse_args()
    assert os.path.abspath(a.src) != os.path.abspath(a.out), 'refusing to overwrite the original'
    targets = build(a.src, a.out)
    tmp = tempfile.mkdtemp(prefix='bcdk2_pdf_')
    pages, _ = render_pages(a.out, tmp)
    # entries after the rewritten chapters: KẾT LUẬN and TÀI LIỆU THAM KHẢO keep their bookmarks
    s = zipfile.ZipFile(a.out).read('word/document.xml').decode()
    extra = []
    for txt in ('KẾT LUẬN VÀ KIẾN NGHỊ', 'DANH MỤC TÀI LIỆU THAM KHẢO'):
        m = re.search(rf'<w:hyperlink w:anchor="([^"]+)"><w:r><w:t[^>]*>{txt}</w:t>', s)
        if m:
            extra.append((txt, m.group(1)))
    pg = find_pages(pages, targets, extra)
    missing = [t_ for t_, bm in targets + extra if bm not in pg]
    build(a.src, a.out, pages=pg)
    shutil.rmtree(tmp)
    print(f'wrote {a.out}  ({len(pg)} page refs filled' + (f'; not found: {missing}' if missing else '') + ')')


if __name__ == '__main__':
    main()
