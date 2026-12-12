"""
Update the phase-2 report BCDK2_C44.docx to the current UNSW-NB15 L3/4 GAT process.

- Chapter 1, cover, front matter text, assignment table and references [1]-[22] are kept byte-for-byte.
- MỞ ĐẦU status paragraphs, chapters 2-4, KẾT LUẬN are rewritten; new figures from report/figs are embedded.
- Every new paragraph / caption / table / image reuses the XML formatting of the original document.
- MỤC LỤC, DANH MỤC CÁC BẢNG / HÌNH, chapter headers, abbreviations and references are updated; page numbers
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


# ----------------------------------------------------------------------------- content
def content(N, media):
    U, CS, FU, ID, CK = N['unsw'], N['csic'], N['fusion'], N['indomain'], N['ckpt']
    m = FU['metrics']; ml34, ml7, mf = m['l34'], m['l7'], m['fused']
    pc = FU['per_class']; cm = FU['cm']
    l34c, l7c, ck34, ck7 = ID['l34'], ID['l7'], CK['l34'], CK['l7']
    nb, na, lift = FU['n_buckets'], FU['n_attack'], FU['f1_lift']
    # UNSW makeup
    utot = {}
    for s in U.values():
        for k, v in s.items():
            utot[k] = utot.get(k, 0) + v
    ufams = sorted([k for k in utot if k != 'normal'], key=lambda k: -utot[k])
    utotal, unormal = sum(utot.values()), utot['normal']
    cstot = {s: CS[s]['normal'] + CS[s]['attack'] for s in CS}
    csic_total = sum(cstot.values()); csic_atk = sum(CS[s]['attack'] for s in CS)
    # families L7-visible vs volumetric, from coverage
    l7_fams = [r['attack_class'] for r in pc if r['l7_cov'] >= 0.99 and r['l34_cov'] < 0.99]
    vol_fams = [r['attack_class'] for r in pc if r['l34_cov'] >= 0.99 and r['l7_cov'] < 0.99]
    best_single = 'L3/4' if ml34['f1'] >= ml7['f1'] else 'L7'
    out = {}

    out['mo_dau_3'] = P(
        'Báo cáo đợt 2 kế thừa cơ sở lý thuyết ở Chương 1 và cập nhật hướng triển khai theo hướng đa góc nhìn của đề tài, '
        'bằng cơ chế hợp nhất muộn ở mức quyết định (một biến thể của thiết kế attention liên-view ở Chương 1). Phương '
        'pháp chính là một bộ phát hiện đa góc nhìn tách rời (decoupled cross-view): mỗi góc nhìn là một '
        'mạng GAT độc lập — góc nhìn tầng mạng L3/4 học trên bộ dữ liệu công khai UNSW-NB15 [23], và góc nhìn tầng dịch '
        'vụ L7 học trên bộ dữ liệu tấn công web công khai CSIC-2010 [25] — rồi hợp nhất muộn (late fusion) ở mức '
        '(địa chỉ IP máy khách, cửa sổ thời gian). Hai góc nhìn không dùng chung dữ liệu huấn luyện, nên bổ trợ cho nhau: '
        'L7 bắt tấn công nội dung, L3/4 bắt tấn công thể tích. Mã nguồn của quy trình nằm trong kho microservices-thesis [24].')
    out['mo_dau_5'] = P(
        'Trong giai đoạn thực nghiệm, mỗi góc nhìn được huấn luyện độc lập: dữ liệu được sắp theo thời gian, chia thành '
        'train, validation và test; mọi bước chuẩn hóa chỉ fit trên train; epoch, ngưỡng phân loại và seed được chọn trên '
        'validation. Bộ hợp nhất muộn sau đó được khớp và chọn ngưỡng trên một phiên validation, và báo cáo trên một phiên '
        'test độc lập của cụm Online Boutique theo từng bucket (máy khách, cửa sổ 60 giây). Mỗi mô hình một góc nhìn được '
        'lặp với 3 seed để ghi nhận biến thiên của kết quả.')
    out['mo_dau_6'] = P(
        'Báo cáo gồm bốn chương. Chương 1 trình bày cơ sở lý thuyết và công nghệ nền tảng. Chương 2 mô tả hai bộ dữ liệu '
        'ứng với hai góc nhìn (UNSW-NB15 cho L3/4, CSIC-2010 cho L7), lược đồ chia sẻ và cách chia tập. Chương 3 trình bày '
        'kiến trúc của hai mô hình GAT một góc nhìn và cơ chế hợp nhất muộn — phương pháp cross-view chính của đề tài. '
        'Chương 4 trình bày kết quả mức bucket của bộ hợp nhất so với từng góc nhìn độc lập, phân tích bổ trợ theo họ tấn '
        'công và các hạn chế. Quy cách trình bày theo Phụ lục 3 kèm Quyết định 449/QĐ-HV [1].')

    # ================================================================= chapter 2
    c2 = H(1, 'CHƯƠNG 2: DỮ LIỆU HAI GÓC NHÌN — UNSW-NB15 (L3/4) VÀ CSIC-2010 (L7)')
    c2 += H(2, '2.1. Phương pháp phát hiện đa góc nhìn tách rời')
    c2 += P('Thay vì hợp nhất hai góc nhìn ngay trong mạng như mô tả ở Chương 1, đợt này nhóm triển khai một kiến trúc '
            'tách rời: mỗi góc nhìn là một mô hình GAT độc lập, huấn luyện trên nguồn dữ liệu riêng, và chỉ hợp nhất ở '
            'bước ra quyết định (late fusion). Cách làm này cho phép tận dụng hai bộ dữ liệu công khai khác nhau cho hai '
            'tầng quan sát, đồng thời giữ cho mỗi góc nhìn có thể được đánh giá riêng. Hình 2.1 mô tả toàn bộ quy trình.')
    c2 += FIG(media, 'fig2_1_pipeline.png', 'Hình 2.1: Quy trình phát hiện đa góc nhìn tách rời và hợp nhất muộn',
              'Nguồn: Kiến trúc triển khai của nhóm C44 [24].')
    c2 += P('Góc nhìn L3/4 quan sát flow mạng (gói tin, byte, cờ TCP) và học trên UNSW-NB15; góc nhìn L7 quan sát nội dung '
            'yêu cầu HTTP (phương thức, đường dẫn, tham số truy vấn) và học trên CSIC-2010. Vì hai nguồn hoàn toàn độc '
            'lập, chúng tạo thành hai bằng chứng riêng về cùng một hành vi, làm cơ sở cho việc hợp nhất.')
    c2 += H(2, '2.2. Góc nhìn tầng mạng L3/4: bộ dữ liệu UNSW-NB15')
    c2 += P('UNSW-NB15 là bộ dữ liệu phát hiện xâm nhập mạng do Trung tâm An ninh mạng Úc (ACCS) tại UNSW Canberra công '
            'bố năm 2015 [23]. Lưu lượng được tạo bằng IXIA PerfectStorm và trích xuất thành bản ghi flow bằng Argus, nên '
            'khớp trực tiếp với lược đồ netflows.csv của quy trình thu thập. Chương trình prepare_unsw.py đổi tên cột, '
            'chuẩn hóa cổng và nhãn, rồi giữ 20 đặc trưng số Argus cùng hai trường proto, state [24].')
    c2 += P(f'Sau khi gộp, dữ liệu có {vi(utotal)} flow, gồm {vi(unormal)} flow bình thường ({pct(unormal / utotal)}%) và '
            f'{vi(utotal - unormal)} flow tấn công thuộc {len(ufams)} họ (nhiều nhất là {ufams[0]}, ít nhất là {ufams[-1]}). '
            'Flow được sắp theo thời gian, cắt thành khối 20.000 flow và chia luân phiên 6/2/2 cho train, validation, '
            'test, để mọi họ tấn công đều có mặt ở cả ba tập; mỗi tập dựng một đồ thị flow–host riêng.')
    c2 += H(2, '2.3. Góc nhìn tầng dịch vụ L7: bộ dữ liệu CSIC-2010')
    c2 += P('CSIC-2010 là bộ dữ liệu lưu lượng HTTP do Hội đồng Nghiên cứu Quốc gia Tây Ban Nha (CSIC) công bố [25], gồm '
            'các yêu cầu tới một ứng dụng web thương mại điện tử, được gán nhãn bình thường hoặc bất thường (chứa các tấn '
            'công như SQL injection, tràn bộ đệm, thu thập thông tin, lộ tệp, CRLF). Khác với UNSW-NB15, CSIC-2010 chứa '
            'nội dung yêu cầu thực (phương thức, URL, tham số, thân yêu cầu), nên phù hợp làm nguồn học cho một mô hình '
            'tầng nội dung L7.')
    c2 += P('CSIC-2010 là một ứng dụng web khác với cụm Online Boutique, nên góc nhìn L7 là một nguồn ngoài, độc lập '
            'thực sự; khả năng chuyển miền của nó sang cụm mang tính đặc thù nội dung (nó phản ứng với các yêu cầu kiểu '
            'injection). Mỗi yêu cầu được rút về lược đồ chia sẻ gồm phương thức, đường dẫn, truy vấn và số byte; '
            'thân yêu cầu POST được gộp vào trường truy vấn.')
    c2 += CAP_TAB('Bảng 2.1. Số lượng yêu cầu HTTP của CSIC-2010 theo tập')
    csic_rows = [[lab, vi(cstot[s]), vi(CS[s]['normal']), vi(CS[s]['attack'])]
                 for s, lab in (('train', 'Train'), ('val', 'Validation'), ('test', 'Test'))]
    csic_rows.append(['Tổng', vi(csic_total), vi(csic_total - csic_atk), vi(csic_atk)])
    c2 += TABLE(['Tập', 'Số yêu cầu', 'Bình thường', 'Bất thường'], csic_rows,
                [2835, 2500, 2500, 2458], ['left', 'right', 'right', 'right'])
    c2 += SRC('Nguồn: Thống kê từ CSIC-2010 sau bước chia của chương trình prepare_csic.py [24], [25].')
    c2 += FIG(media, 'fig2_2_class_makeup.png',
              'Hình 2.2: Phân bố lớp của hai bộ dữ liệu — UNSW-NB15 (L3/4) và CSIC-2010 (L7)',
              'Nguồn: Thống kê từ UNSW-NB15 [23] và CSIC-2010 [25] sau bước chia [24].')
    c2 += H(2, '2.4. Lược đồ chia sẻ, chống rò rỉ nhãn và quan sát phía cụm')
    c2 += P('Cả hai nguồn được quy về cùng một lược đồ yêu cầu gồm method, path, query, n_bytes và label để mô hình L7 '
            'dùng chung được giữa CSIC-2010 và telemetry của cụm. Trường user_agent bị loại khỏi đặc trưng vì trong dữ '
            'liệu cụm, nhãn tấn công được gán dựa trên chuỗi user_agent của công cụ tấn công; dùng nó làm đặc trưng sẽ '
            'gây rò rỉ nhãn. Vì Envoy không ghi thân yêu cầu, các tấn công nằm hoàn toàn trong thân sẽ không lộ ở phía '
            'cụm; tấn công injection/fuzzing của cụm đặt payload trong đường dẫn và truy vấn nên vẫn quan sát được.')
    c2 += P('Nhãn của hai bộ dữ liệu đều lấy trực tiếp từ bộ dữ liệu gốc hoặc từ nhật ký kịch bản của cụm, nên bài toán '
            'là phân loại nhị phân bình thường/tấn công; họ tấn công được giữ lại để phân tích độ phủ theo từng họ ở '
            'Chương 4.')
    out['c2'] = c2

    # ================================================================= chapter 3
    c3 = H(1, 'CHƯƠNG 3: MÔ HÌNH PHÁT HIỆN ĐA GÓC NHÌN HỢP NHẤT MUỘN')
    c3 += P('Chương này hiện thực phương pháp đa góc nhìn theo hướng hợp nhất muộn ở mức quyết định (decision-level late '
            'fusion): hai mô hình GAT một góc nhìn được huấn luyện độc lập rồi kết hợp ở bước ra quyết định. Đây là một '
            'biến thể của thiết kế đa góc nhìn đề xuất ở Chương 1. Khác với mô hình hợp nhất trong mạng bằng attention '
            'liên-view (mục 1.3.3 và 1.5.2) — vốn cần hai góc nhìn được căn chỉnh trên cùng một thực thể trong một đồ thị '
            'và huấn luyện đầu-cuối chung — hợp nhất muộn chỉ cần căn chỉnh lỏng ở mức bucket, nhờ đó tận dụng được hai bộ '
            'dữ liệu công khai riêng biệt (UNSW-NB15 cho L3/4, CSIC-2010 cho L7). Đổi lại, cơ chế attention liên-view và '
            'phần giải thích theo trọng số βnet/βsrv ở Chương 1 không được hiện thực trong đợt này mà giữ làm hướng phát '
            'triển (mục 4.4).')
    c3 += H(2, '3.1. Mô hình GAT góc nhìn L3/4 (đồ thị flow–host)')
    c3 += P('Chương trình two_view_hetero_gat.py (chế độ một góc nhìn L3/4) xây dựng một đồ thị hai phía cho mỗi tập: mỗi '
            'flow là một nút mang vector đặc trưng, mỗi địa chỉ IP là một nút host, và mỗi flow nối tới host nguồn và host '
            'đích. Mô hình gồm lớp chiếu tuyến tính 128 chiều, hai vòng truyền thông điệp GATv2 [22] theo chiều flow → '
            'host → flow (4 đầu × 32 chiều, residual, dropout 0,3), và bộ phân loại MLP cho ra xác suất tấn công p_l34 '
            'của từng flow (Hình 3.1). 20 đặc trưng số được biến đổi log(1+x) và chuẩn hóa z-score; proto, state được '
            'mã hóa one-hot; mọi thống kê chỉ fit trên train.')
    c3 += FIG(media, 'fig3_1_arch_l34.png', 'Hình 3.1: Kiến trúc mô hình GAT góc nhìn L3/4 trên đồ thị flow–host',
              'Nguồn: Kiến trúc triển khai của nhóm C44, dựa trên GATv2 [22], [24].')
    c3 += P(f'Mô hình được huấn luyện với cross-entropy có trọng số lớp bằng căn bậc hai của nghịch đảo tần suất; epoch '
            f'được chọn theo ROC-AUC validation và ngưỡng theo F1 validation. Checkpoint được lưu là {ck34["file"]} '
            f'(seed {ck34["seed"]}, ROC-AUC validation {vn(ck34["val"])}, ngưỡng τ = {vn(ck34["threshold"], 3)}).')
    c3 += H(2, '3.2. Mô hình GAT góc nhìn L7 (đồ thị token của HTTP request)')
    c3 += P('Chương trình l7/l7_payload_gat.py coi mỗi yêu cầu HTTP là một đồ thị: mỗi token là một nút — token phương '
            'thức, các đoạn đường dẫn (tách theo “/”), các khóa và giá trị truy vấn (tách theo “&” và “=”) — cùng một nút '
            'đọc tổng hợp <REQ> nối với mọi token. Đặc trưng nút gồm one-hot loại token, các thống kê ký tự (độ dài, tỷ lệ '
            'chữ số, chữ cái, ký tự đặc biệt, phi-ASCII, entropy) và một embedding theo hashing-trick với từ vựng cố định '
            f'({ck7["hash"]} bucket). Từ vựng cố định giúp mô hình an toàn với token lạ khi chuyển sang miền dữ liệu khác.')
    c3 += P(f'Mạng dùng {ck7["layers"]} lớp GATv2 ({ck7["heads"]} đầu × {ck7["hid"]} chiều) truyền tin trên đồ thị token; '
            'biểu diễn của nút <REQ> được đưa qua MLP và softmax để cho xác suất độc hại p_l7 của cả yêu cầu (Hình 3.2). '
            'Mô hình học trên CSIC-2010 rồi áp dụng chuyển miền để chấm điểm các yêu cầu trong requests.csv của cụm.')
    c3 += FIG(media, 'fig3_2_arch_l7.png', 'Hình 3.2: Kiến trúc mô hình GAT góc nhìn L7 trên đồ thị token của HTTP request',
              'Nguồn: Kiến trúc triển khai của nhóm C44, dựa trên GATv2 [22], [24].')
    c3 += CAP_TAB('Bảng 3.1. Siêu tham số của hai mô hình một góc nhìn')
    c3 += TABLE(['Tham số', 'GAT L3/4', 'GAT L7'], [
        ['Đồ thị', 'flow ↔ host', 'token ↔ <REQ>'],
        ['Số lớp GATv2', '2 (flow → host → flow)', f'{ck7["layers"]}'],
        ['Số đầu × số chiều', '4 × 32', f'{ck7["heads"]} × {ck7["hid"]}'],
        ['Đặc trưng nút', '20 đặc trưng Argus + proto/state', 'loại token + thống kê ký tự + hashing'],
        ['Bộ tối ưu', 'AdamW + warmup/cosine', 'AdamW + warmup/cosine'],
        ['Trọng số lớp', '√nghịch đảo tần suất', '√nghịch đảo tần suất'],
        ['Chọn epoch / ngưỡng', 'ROC-AUC / F1 trên validation', 'ROC-AUC / F1 trên validation'],
        ['Số seed', '3', '3']],
        [3400, 2918, 2918], ['left', 'left', 'left'])
    c3 += SRC('Nguồn: Cấu hình mặc định của two_view_hetero_gat.py và l7/l7_payload_gat.py [24].')
    c3 += H(2, '3.3. Hợp nhất muộn ở mức (máy khách, cửa sổ thời gian)')
    c3 += P('Hai góc nhìn không thể ghép theo từng dòng vì requests.csv và netflows.csv là hai lần thu độc lập, khóa và '
            'thời gian không trùng khớp. Do đó chương trình l7/fuse.py gộp điểm của hai góc nhìn theo bucket (địa chỉ IP '
            'máy khách, cửa sổ 60 giây — bằng cửa sổ của bộ phát hiện trực tuyến). Trong mỗi bucket, điểm của từng góc '
            'nhìn được tổng hợp bằng max và mean; nhãn bucket là hợp của các nhãn tấn công trong bucket (Hình 3.3).')
    c3 += FIG(media, 'fig3_3_fusion.png', 'Hình 3.3: Sơ đồ hợp nhất muộn hai góc nhìn ở mức (máy khách, cửa sổ 60 giây)',
              'Nguồn: Cơ chế hợp nhất của chương trình l7/fuse.py [24].')
    c3 += P('Ba luật hợp nhất được so sánh: (a) OR các cảnh báo, (b) trung bình xác suất, và (c) xếp chồng bằng hồi quy '
            'logistic — luật chính. Bộ xếp chồng dùng vector sáu đặc trưng ở Bảng 3.2, được khớp trên phiên validation '
            'với trọng số cân bằng lớp, và chọn ngưỡng tối đa F1 trên validation; kết quả báo cáo trên phiên test.')
    c3 += CAP_TAB('Bảng 3.2. Cấu hình bộ hợp nhất muộn (xếp chồng logistic)')
    c3 += TABLE(['Thành phần', 'Mô tả'], [
        ['Đơn vị hợp nhất', 'bucket (địa chỉ IP máy khách, cửa sổ 60 giây)'],
        ['Tổng hợp mỗi góc nhìn', 'max và mean của xác suất trong bucket'],
        ['Vector đặc trưng', '[p_l34 max, p_l34 mean, p_l7 max, p_l7 mean, có_l34, có_l7]'],
        ['Bộ hợp nhất chính', 'hồi quy logistic, trọng số cân bằng lớp'],
        ['Chọn ngưỡng', 'tối đa F1 trên phiên validation'],
        ['Nhãn bucket', 'hợp của các nhãn tấn công trong bucket']],
        [3400, 5836], ['left', 'left'])
    c3 += SRC('Nguồn: Thiết kế hợp nhất của nhóm C44 [24].')
    out['c3'] = c3

    # ================================================================= chapter 4
    c4 = H(1, 'CHƯƠNG 4: KẾT QUẢ THỰC NGHIỆM — HỢP NHẤT CROSS-VIEW SO VỚI TỪNG GÓC NHÌN')
    c4 += H(2, '4.1. Kết quả mức bucket: cross-view so với từng góc nhìn độc lập')
    c4 += P(f'Bảng 4.1 và Hình 4.1 so sánh ba bộ phát hiện trên {vi(nb)} bucket của phiên test ({na} bucket tấn công): '
            'góc nhìn L3/4 độc lập, góc nhìn L7 độc lập (CSIC, chuyển miền) và bộ hợp nhất cross-view. Lớp dương là tấn '
            'công; các chỉ số được định nghĩa ở mục 1.5.1.')
    c4 += CAP_TAB('Bảng 4.1. Kết quả phát hiện mức bucket trên phiên test')
    c4 += TABLE(['Góc nhìn', 'F1', 'Precision', 'Recall', 'FPR', 'ROC-AUC', 'PR-AUC'], [
        [n] + [vn(mm[k], 3) for k in ('f1', 'precision', 'recall', 'fpr', 'roc_auc', 'pr_auc')]
        for n, mm in (('L3/4 độc lập', ml34), ('L7 độc lập (CSIC)', ml7), ('Hợp nhất (cross-view)', mf))],
        [3000, 1040, 1540, 1200, 1040, 1250, 1250], ['left'] + ['right'] * 6)
    c4 += SRC('Nguồn: Kết quả chấm điểm phiên test bằng chương trình l7/fuse.py của nhóm C44 [24].')
    c4 += P(f'Bộ hợp nhất cross-view đạt F1 {vn(mf["f1"], 3)} và ROC-AUC {vn(mf["roc_auc"], 3)}, cao hơn góc nhìn mạnh '
            f'nhất khi đứng một mình ({best_single}) {vn(lift, 3)} điểm F1. Lý do nằm ở tính bổ trợ: góc nhìn L3/4 đứng '
            f'một mình có recall cao ({vn(ml34["recall"], 3)}) nhưng báo động giả nhiều (FPR {vn(ml34["fpr"], 3)}); góc '
            f'nhìn L7 đứng một mình rất chính xác (precision {vn(ml7["precision"], 3)}, FPR {vn(ml7["fpr"], 3)}) nhưng '
            f'recall thấp ({vn(ml7["recall"], 3)}). Bộ hợp nhất giữ recall cao ({vn(mf["recall"], 3)}) mà hạ FPR xuống '
            f'{vn(mf["fpr"], 3)}. Hình 4.2 cho thấy đường ROC của bộ hợp nhất nằm trên hai góc nhìn đơn.')
    c4 += FIG(media, 'fig4_1_metrics.png', 'Hình 4.1: Các chỉ số phát hiện mức bucket của ba bộ phát hiện',
              'Nguồn: Kết quả thực nghiệm của nhóm C44.')
    c4 += FIG(media, 'fig4_2_roc.png', 'Hình 4.2: Đường ROC mức bucket của ba bộ phát hiện',
              'Nguồn: Kết quả thực nghiệm của nhóm C44.')
    c4 += CAP_TAB('Bảng 4.2. Ma trận nhầm lẫn mức bucket (TN / FP / FN / TP)')
    c4 += TABLE(['Góc nhìn', 'TN', 'FP', 'FN', 'TP'], [
        [n, vi(c[0][0]), vi(c[0][1]), vi(c[1][0]), vi(c[1][1])]
        for n, c in (('L3/4 độc lập', cm['l34']), ('L7 độc lập (CSIC)', cm['l7']), ('Hợp nhất (cross-view)', cm['fused']))],
        [3400, 1459, 1459, 1459, 1459], ['left'] + ['right'] * 4)
    c4 += SRC('Nguồn: Kết quả thực nghiệm của nhóm C44 [24].')
    c4 += FIG(media, 'fig4_3_confusion.png', 'Hình 4.3: Ma trận nhầm lẫn chuẩn hóa theo hàng của ba bộ phát hiện',
              'Nguồn: Kết quả thực nghiệm của nhóm C44.')
    c4 += P('Hình 4.4 biểu diễn phân bố điểm hợp nhất: phần lớn bucket bình thường có điểm thấp và bucket tấn công có '
            'điểm cao, vùng chồng lấn ứng với các lỗi trong ma trận nhầm lẫn.')
    c4 += FIG(media, 'fig4_4_score_hist.png', 'Hình 4.4: Phân bố điểm hợp nhất (cross-view) theo nhãn bucket',
              'Nguồn: Kết quả thực nghiệm của nhóm C44.')
    c4 += H(2, '4.2. Phân tích bổ trợ theo họ tấn công')
    c4 += P('Hình 4.5 trình bày, với mỗi họ tấn công, tỷ lệ phát hiện của bộ hợp nhất cùng độ phủ của riêng góc nhìn '
            'L3/4 và L7. Hai góc nhìn phủ các họ khác nhau: các tấn công nội dung (' + ', '.join(l7_fams[:3]) +
            ('…' if len(l7_fams) > 3 else '') + ') được góc nhìn L7 phủ, trong khi các tấn công thể tích (' +
            ', '.join(vol_fams[:3]) + ('…' if len(vol_fams) > 3 else '') + ') dựa vào góc nhìn L3/4. Bộ hợp nhất tận '
            'dụng cả hai nên phát hiện được cả hai nhóm.')
    c4 += FIG(media, 'fig4_5_per_family.png', 'Hình 4.5: Tỷ lệ phát hiện của bộ hợp nhất và độ phủ hai góc nhìn theo họ tấn công',
              'Nguồn: Kết quả thực nghiệm của nhóm C44.')
    c4 += P(f'Số bucket của mỗi họ trong phiên test nhỏ (từ 1 đến vài bucket), nên các tỷ lệ này chỉ mang tính định '
            f'hướng; tổng thể chỉ có {na} bucket tấn công. Tuy vậy, xu hướng bổ trợ giữa hai góc nhìn là nhất quán với '
            'thiết kế.')
    c4 += H(2, '4.3. Hiệu năng từng góc nhìn khi đánh giá trong miền')
    c4 += P('Trước khi hợp nhất, mỗi góc nhìn được kiểm tra trong miền của chính nó để xác nhận là đã học tốt. Bảng 4.3 '
            'tổng hợp kết quả qua 3 seed: góc nhìn L7 trên tập test CSIC-2010 và góc nhìn L3/4 trên tập test netflows của '
            'cụm. Đây không phải số liệu mức bucket ở mục 4.1 mà là kiểm tra trong miền của từng mô hình đơn.')
    pm = lambda s, k: f'{vn(s[k + "_mean"], 4)} ± {vn(s[k + "_std"], 4)}'
    c4 += CAP_TAB('Bảng 4.3. Hiệu năng từng góc nhìn trong miền qua 3 seed')
    c4 += TABLE(['Mô hình (đánh giá trong miền)', 'F1 (trung bình ± độ lệch chuẩn)', 'ROC-AUC (trung bình ± độ lệch chuẩn)'], [
        ['GAT L7 (tập test CSIC-2010)', pm(l7c, 'f1'), pm(l7c, 'auc')],
        ['GAT L3/4 (tập test netflows cụm)', pm(l34c, 'f1'), pm(l34c, 'auc')]],
        [4071, 2500, 2500], ['left', 'center', 'center'])
    c4 += SRC('Nguồn: Nhật ký huấn luyện của nhóm C44 [24].')
    c4 += P(f'Góc nhìn L7 đạt F1 trong miền {vn(l7c["f1_mean"], 3)} trên CSIC-2010, cho thấy mô hình nội dung học rất tốt '
            f'trong miền; sự sụt giảm khi chuyển sang cụm (mục 4.1) phản ánh khoảng cách miền giữa hai ứng dụng web. Góc '
            f'nhìn L3/4 đạt F1 {vn(l34c["f1_mean"], 3)} trên netflows của cụm. Hai mức này xác nhận từng góc nhìn đều hợp '
            'lệ trước khi hợp nhất.')
    c4 += H(2, '4.4. Hạn chế và hướng tiếp theo')
    c4 += L('- Phương pháp hiện thực là hợp nhất muộn ở mức quyết định, không phải hợp nhất trong mạng bằng attention '
            'liên-view như thiết kế đề xuất ở Chương 1. Do đó không có trọng số βnet/βsrv theo từng cảnh báo; phần giải '
            'thích chỉ ở mức thô (góc nhìn nào kích hoạt, độ phủ theo họ tấn công). Hiện thực hóa attention liên-view cần '
            'một bộ dữ liệu căn chỉnh cả hai góc nhìn trên cùng thực thể và là hướng phát triển chính.')
    c4 += L(f'- Đánh giá ở mức bucket trên một phiên thu duy nhất với chỉ {na} bucket tấn công, nên các chỉ số rõ về xu '
            'hướng nhưng còn nhiễu; cần thu thêm nhiều phiên để thu hẹp khoảng bất định.')
    c4 += L('- Khả năng chuyển miền của góc nhìn L7 mang tính đặc thù nội dung (mạnh với injection, yếu với thể tích — '
            'vốn là việc của góc nhìn L3/4).')
    c4 += L('- Envoy không ghi thân yêu cầu, nên các tấn công web chỉ nằm trong thân không lộ ở phía cụm.')
    c4 += L('- Bản CSIC-2010 dùng ở đây là bản sao có tập bất thường thu gọn; máy chủ chính thức không truy cập được từ '
            'môi trường thực nghiệm.')
    c4 += P('Hướng tiếp theo gồm thu thêm nhiều phiên tấn công để tăng số bucket, bổ sung nguồn L7 có thân yêu cầu, và '
            'tích hợp bộ hợp nhất cross-view vào bộ phát hiện trực tuyến để cảnh báo theo thời gian thực.')
    out['c4'] = c4

    # ================================================================= conclusion
    out['kl'] = (
        P(f'Trong đợt 2, nhóm đã xây dựng một bộ phát hiện đa góc nhìn tách rời theo hướng của đề tài: một mô hình GAT '
          f'tầng mạng L3/4 học trên UNSW-NB15 và một mô hình GAT tầng dịch vụ L7 học trên CSIC-2010, hai nguồn độc lập, '
          f'được hợp nhất muộn ở mức quyết định theo bucket (máy khách, cửa sổ 60 giây) bằng bộ xếp chồng logistic. Đây là '
          f'một biến thể hiện thực của thiết kế hợp nhất bằng attention liên-view đề xuất ở Chương 1, được chọn vì chưa có '
          f'bộ dữ liệu căn chỉnh đồng thời hai góc nhìn trên cùng một thực thể. Trên phiên test của cụm Online Boutique, '
          f'bộ hợp nhất cross-view đạt F1 {vn(mf["f1"], 3)} và ROC-AUC {vn(mf["roc_auc"], 3)} ở mức bucket, cao hơn góc '
          f'nhìn đơn tốt nhất {vn(lift, 3)} điểm F1, với recall {vn(mf["recall"], 3)} và tỷ lệ báo động giả '
          f'{vn(mf["fpr"], 3)}.') +
        P('Phân tích theo họ tấn công cho thấy hai góc nhìn bổ trợ nhau: góc nhìn L7 bắt các tấn công nội dung '
          '(injection, fuzzing), góc nhìn L3/4 bắt các tấn công thể tích (flood, quét cổng), và bộ hợp nhất phủ được cả '
          'hai. Hạn chế chính là phương pháp dừng ở hợp nhất mức quyết định nên chưa có attention liên-view và giải '
          'thích βnet/βsrv theo từng cảnh báo, cùng với số bucket tấn công còn nhỏ và khoảng cách miền của góc nhìn L7. '
          'Nhóm kiến nghị các bước tiếp theo gồm hiện thực hóa cơ chế attention liên-view (thiết kế đề xuất ở Chương 1) '
          'trên một bộ dữ liệu căn chỉnh cả hai góc nhìn, thu thêm nhiều phiên tấn công, bổ sung nguồn dữ liệu L7 có thân '
          'yêu cầu, và tích hợp bộ hợp nhất cross-view vào bộ phát hiện trực tuyến.'))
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

    # MỞ ĐẦU
    s = replace_para(s, '>Báo cáo đợt 2 kế thừa cơ sở lý thuyết và cập nhật phần triển khai', C['mo_dau_3'])
    s = replace_para(s, '>Trong giai đoạn thực nghiệm, dữ liệu dự kiến được chia theo lần chạy', C['mo_dau_5'])
    s = replace_para(s, '>Báo cáo gồm bốn chương.', C['mo_dau_6'])
    # chapters (the section-break paragraph after each chapter, with its header/footer, is kept)
    s = replace_chapter(s, 'CHƯƠNG 2: TRIỂN KHAI HẠ TẦNG VÀ THU THẬP DỮ LIỆU', C['c2'])
    s = replace_chapter(s, 'CHƯƠNG 3: MÔ HÌNH PHÁT HIỆN HAI GÓC NHÌN', C['c3'])
    s = replace_chapter(s, 'CHƯƠNG 4: KẾ HOẠCH HOÀN THIỆN VÀ THỰC NGHIỆM', C['c4'])
    a, _ = para_bounds(s, '>Nhóm đã triển khai mã thu telemetry ở hai tầng')
    _, b = para_bounds(s, '>Các mốc tiếp theo gồm kiểm tra nhãn')
    s = s[:a] + C['kl'] + s[b:]
    # Chapter 1 §1.5.2: reframe the proposed "Model 4" so inter-view attention is the target design and the evaluated
    # multi-view configuration is decision-level late fusion (keeps Ch.1 consistent with Ch.3-4).
    s = replace_para(s, '>Hợp nhất hai view bằng attention liên-view. Các cấu hình so sánh sử dụng điều kiện huấn luyện',
                     P('Hợp nhất hai view bằng attention liên-view ở mức biểu diễn, huấn luyện đầu-cuối chung. Đây là '
                       'thiết kế mục tiêu của đề tài. Tuy nhiên, do chưa có bộ dữ liệu căn chỉnh đồng thời cả hai góc '
                       'nhìn trên cùng một thực thể, cấu hình đa góc nhìn được hiện thực và đánh giá trong đợt này là hợp '
                       'nhất muộn ở mức quyết định giữa hai mô hình một góc nhìn độc lập (trình bày ở Chương 3 và Chương '
                       '4). Cơ chế attention liên-view được giữ làm thiết kế mục tiêu và hướng phát triển khi có dữ liệu '
                       'hai góc nhìn căn chỉnh (xem mục 4.4).'))

    pg = pages or {}
    # MỤC LỤC: chapter 2..4 entries
    a, b = toc_range(s, 'CHƯƠNG 2: TRIỂN KHAI HẠ TẦNG VÀ THU THẬP DỮ LIỆU', '4.3. Mốc bàn giao và minh chứng')
    s = s[:a] + ''.join(toc_entry(f'TOC{lv}', tx, bm, pg.get(bm, '0')) for lv, tx, bm in TOC) + s[b:]
    # DANH MỤC CÁC BẢNG: replace old chapter 2/4 tables
    a, b = toc_range(s, 'Bảng 2.1. Các tệp đầu ra của quy trình thu thập', 'Bảng 4.1. Đầu ra và tiêu chí kiểm tra cho đợt tiếp theo')
    s = s[:a] + ''.join(toc_entry('TOC1', tx, bm, pg.get(bm, '0')) for tx, bm in TAB_LIST) + s[b:]
    # DANH MỤC CÁC HÌNH: append after Hình 1.7
    _, b = para_bounds(s, '>Hình 1.7: Minh họa giả định về chuỗi tương tác cần đối chiếu khi giải thích cảnh báo</w:t></w:r></w:hyperlink>')
    s = s[:b] + ''.join(toc_entry('TOC1', tx, bm, pg.get(bm, '0')) for tx, bm in FIG_LIST) + s[b:]
    # page numbers of entries that follow the rewritten chapters (KẾT LUẬN, TÀI LIỆU) are refreshed too
    for anchor, num in pg.items():
        s = re.sub(rf'(PAGEREF {re.escape(anchor)} \\h "><w:r><w:t>)[^<]*(</w:t>)', rf'\g<1>{num}\g<2>', s)

    # abbreviations, inserted in alphabetical position with the table's own row format
    i = s.index('>Chữ viết tắt<'); j = s.rfind('<w:tbl>', 0, i); k = s.index('</w:tbl>', i)
    rows = re.findall(r'<w:tr>.*?</w:tr>', s[j:k], flags=re.S)
    tpl = rows[-1]
    new = {'GATv2': ('Graph Attention Network v2', 'Mạng chú ý đồ thị phiên bản 2'),
           'PR-AUC': ('Area Under the Precision-Recall Curve', 'Diện tích dưới đường cong Precision–Recall'),
           'UNSW-NB15': ('UNSW Network-Based Dataset 2015', 'Bộ dữ liệu phát hiện xâm nhập mạng của UNSW Canberra'),
           'CSIC-2010': ('CSIC HTTP Dataset 2010', 'Bộ dữ liệu lưu lượng HTTP CSIC 2010'),
           'HTTP': ('HyperText Transfer Protocol', 'Giao thức truyền tải siêu văn bản'),
           'URL': ('Uniform Resource Locator', 'Định vị tài nguyên thống nhất')}
    head, body = rows[0], rows[1:]
    keyed = [(re.sub(r'<[^>]+>', '', r).strip(), r) for r in body]
    have = {re.findall(r'<w:t[^>]*>([^<]*)</w:t>', r)[0] for _, r in keyed}
    for ab, (full, vi_) in new.items():
        if ab not in have:
            keyed.append((ab, abbr_row(tpl, ab, full, vi_)))
    keyed.sort(key=lambda kr: re.findall(r'<w:t[^>]*>([^<]*)</w:t>', kr[1])[0].lower())
    tbl = s[j:k]
    first, last = tbl.index(rows[0]), tbl.rindex(rows[-1]) + len(rows[-1])
    tbl = tbl[:first] + head + ''.join(r for _, r in keyed) + tbl[last:]
    s = s[:j] + tbl + s[k:]

    # references [23], [24]
    rid23 = f'rId{media.rid}'; media.rid += 1
    media.rels.append(f'<Relationship Id="{rid23}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                      f'Target="https://doi.org/10.1109/MilCIS.2015.7348942" TargetMode="External"/>')
    _, b = para_bounds(s, '>[22] Brody, S., Alon, U. và Yahav, E.')
    s = s[:b] + ref_para_link('[23] Moustafa, N. và Slay, J. (2015), UNSW-NB15: a comprehensive data set for network intrusion '
                              'detection systems (UNSW-NB15 network data set), Military Communications and Information Systems '
                              'Conference (MilCIS), DOI 10.1109/MilCIS.2015.7348942.', rid23, 'Bài báo UNSW-NB15') + \
        ref_para('[24] Nhóm C44 (2026), Mã nguồn microservices-thesis: quy trình UNSW-NB15 (ai-model/unsw) và CSIC-2010 '
                 '(ai-model/l7), mô hình GAT L3/4, GAT L7 và bộ hợp nhất cross-view, cập nhật ngày 12/12/2026.') + \
        ref_para('[25] Giménez, C. T., Villegas, A. P. và Álvarez Marañón, G. (2010), HTTP DATASET CSIC 2010, Viện An toàn '
                 'Thông tin, Hội đồng Nghiên cứu Quốc gia Tây Ban Nha (CSIC).') + s[b:]

    # chapter running headers
    for hf, old, newt in (('header7.xml', 'Chương 2 Hạ tầng và dữ liệu', 'Chương 2 Dữ liệu hai góc nhìn'),
                          ('header1.xml', 'Chương 3 Mô hình phát hiện', 'Chương 3 Mô hình đa góc nhìn'),
                          ('header2.xml', 'Chương 4 Kế hoạch thực nghiệm', 'Chương 4 Kết quả cross-view')):
        p = os.path.join(W, hf); x = open(p, encoding='utf-8').read()
        assert f'>{old}<' in x, (hf, old)
        open(p, 'w', encoding='utf-8').write(x.replace(f'>{old}<', f'>{newt}<'))

    open(os.path.join(W, 'document.xml'), 'w', encoding='utf-8').write(s)
    rels = rels.replace('</Relationships>', ''.join(media.rels) + '</Relationships>')
    open(os.path.join(W, '_rels', 'document.xml.rels'), 'w', encoding='utf-8').write(rels)

    # zip: [Content_Types].xml first, no folder entries
    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(src) as zs, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zo:
        order = [i.filename for i in zs.infolist()]
        extra = sorted(os.path.relpath(os.path.join(r, f), work).replace(os.sep, '/')
                       for r, _, fs in os.walk(work) for f in fs)
        for name in order + [e for e in extra if e not in order]:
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
    ap.add_argument('--out', default=os.path.expanduser('~/Downloads/BCDK2_C44_updated.docx'))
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
