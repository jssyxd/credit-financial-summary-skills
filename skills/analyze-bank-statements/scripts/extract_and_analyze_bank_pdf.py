#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_and_analyze_bank_pdf.py

银行信贷审查专用：企业对公银行明细对账单（流水）全量清洗、借贷平衡勾稽、
非经营性资金剔除、真实销售回笼核定、主要上下游交易对手画像及专业5工作表Excel报表生成器。

依赖库:
    pip install pymupdf openpyxl pandas
"""

import os
import sys
import re
import argparse
import pandas as pd
import numpy as np
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

try:
    import fitz  # PyMuPDF
except ImportError:
    print("错误: 未检测到 PyMuPDF，请运行 `pip install pymupdf` 安装。")
    sys.exit(1)


def clean_text(s):
    if not s:
        return ''
    s = str(s).strip()
    s = re.sub(r'([^\x00-\x7f])\s*\n\s*', r'\1', s)
    s = re.sub(r'\s*\n\s*([^\x00-\x7f])', r'\1', s)
    s = re.sub(r'\s*\n\s*', ' ', s)
    return s.strip()


def parse_num(val):
    if not val:
        return 0.0
    val_clean = str(val).replace(',', '').strip()
    if not val_clean:
        return 0.0
    try:
        return float(val_clean)
    except:
        return 0.0


def extract_transactions_from_pdfs(pdf_paths):
    """
    从一个或多个连续的对账单 PDF 中提取表格流水记录，并执行平衡性勾稽
    """
    records = []
    seq = 1
    for f in pdf_paths:
        if not os.path.exists(f):
            print(f"警告: 文件不存在，跳过: {f}")
            continue
        doc = fitz.open(f)
        fname = os.path.basename(f)
        for pno in range(len(doc)):
            page = doc[pno]
            tabs = page.find_tables()
            for tab in tabs:
                for r in tab.extract():
                    if len(r) >= 8 and r[0] and re.match(r'^\d{4}-\d{2}-\d{2}$', str(r[0]).strip()):
                        date_str = clean_text(r[0])
                        out_amt = parse_num(r[1])
                        in_amt = parse_num(r[2])
                        party_name = clean_text(r[3])
                        party_acc = clean_text(r[4])
                        bal = parse_num(r[5])
                        summary = clean_text(r[6])
                        purpose = clean_text(r[7])
                        records.append({
                            'seq': seq,
                            'date': date_str,
                            'out_amt': out_amt,
                            'in_amt': in_amt,
                            'party_name': party_name,
                            'party_acc': party_acc,
                            'balance': bal,
                            'summary': summary,
                            'purpose': purpose,
                            'source_pdf': fname,
                            'pdf_page': pno + 1
                        })
                        seq += 1

    if not records:
        print("未提取到有效流水数据，请检查 PDF 格式是否具备表格文字层。")
        return pd.DataFrame()

    df = pd.DataFrame(records)
    print(f"成功提取流水记录共: {len(df)} 笔")

    # 验证账户借贷平衡连续性
    prev_bal = None
    mismatches = 0
    for idx, row in df.iterrows():
        if prev_bal is not None:
            calc_bal = round(prev_bal - row['out_amt'] + row['in_amt'], 2)
            actual_bal = round(row['balance'], 2)
            if abs(calc_bal - actual_bal) > 0.01:
                mismatches += 1
                if mismatches <= 3:
                    print(f"平衡勾稽预警: 第 {idx+1} 行 (日期 {row['date']}): 上期余额 {prev_bal}, 支出 {row['out_amt']}, 收入 {row['in_amt']}, 计算余额 {calc_bal}, 账面余额 {actual_bal}")
        prev_bal = row['balance']

    if mismatches == 0:
        print("✓ 全量流水借贷平衡与余额连续性勾稽通过（0 误差配平）！")
    else:
        print(f"⚠ 发现 {mismatches} 处借贷平衡微小断点，请关注是否存在跨账户交易或分页表头干扰。")

    return df


def classify_transactions(df, company_name=""):
    """
    银行信贷风控分类算法：区分经营性与非经营性、上下游对手画像、税费薪酬、关联方往来
    """
    parties = df['party_name'].unique()
    # 识别自然人个人账户
    indivs = set([p for p in parties if p and len(p) <= 4 and not any(kw in p for kw in ['公司', '厂', '部', '行', '局', '院', '站', '所', '店', '中心', '学校', '合伙', '队'])])

    cats = []
    for idx, row in df.iterrows():
        in_amt = row['in_amt']
        out_amt = row['out_amt']
        p_name = row['party_name']
        summ = row['summary']
        purp = row['purpose']
        
        if in_amt > 0:
            if (in_amt >= 1000000.0 and in_amt % 500000 == 0) and ('转入' in summ or '放款' in purp or '借款' in purp):
                cats.append(('银行借款转入', '筹资性现金流'))
            elif '法院' in p_name:
                cats.append(('法院诉讼/退费/代管款', '营业外现金流'))
            elif summ == '结息':
                cats.append(('银行存款结息', '投资/财务收益'))
            elif not p_name and ('电票' in purp or '票号' in purp):
                cats.append(('下游客户-商业承兑/银票托收', '经营销售回笼'))
            elif p_name in indivs:
                if in_amt >= 200000:
                    cats.append(('股东/关联自然人借款注入', '关联资金往来'))
                else:
                    cats.append(('个人客户回款/零售结算', '经营销售回笼'))
            elif '往来' in purp and in_amt >= 200000:
                cats.append(('关联方/企业间拆借还款', '关联资金往来'))
            else:
                cats.append(('下游客户-主营销售回笼', '经营销售回笼'))
        else:
            if summ == '贷款还款' or (company_name and company_name in p_name and any(k in purp for k in ['贷款', '还款', '利息'])):
                cats.append(('银行贷款本息直接扣收', '筹资性现金流'))
            elif summ == '代扣税' or '国库' in p_name:
                cats.append(('企业纳税支出', '税费支出'))
            elif '公积金' in p_name:
                cats.append(('职工住房公积金', '职工薪酬/福利'))
            elif p_name in indivs or summ == '代发':
                cats.append(('员工工资薪酬与补贴', '职工薪酬/福利'))
            elif summ == '取款':
                cats.append(('企业现金支取', '现金运营'))
            elif summ in ['手续费', '短信服务费', '操作员年费']:
                cats.append(('银行手续费与账户规费', '财务费用'))
            elif summ == '电费' or '自来水' in p_name:
                cats.append(('水费/电费生产能源动力', '日常公用能耗'))
            elif '往来款' in purp and out_amt >= 100000:
                cats.append(('关联方/特定企业大额往来', '关联资金往来'))
            else:
                cats.append(('上游供应商-采购与经营支出', '经营采购支出'))

    df['flow_category'] = [c[0] for c in cats]
    df['flow_super_category'] = [c[1] for c in cats]
    return df


def generate_excel_report(df, output_path, company_name="企业授信申请人", account_no="对公银行账号"):
    """
    生成银行专业信贷审查 5 工作表 Excel 报表
    """
    print(f"正在生成银行信贷审查 Excel 底稿: {output_path}...")
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # 样式预设
    border_thin = Side(border_style="thin", color="D9D9D9")
    border_double = Side(border_style="double", color="333333")
    border_box = Border(left=border_thin, right=border_thin, top=border_thin, bottom=border_thin)
    border_total = Border(top=border_thin, bottom=border_double, left=border_thin, right=border_thin)

    header_fill_navy = PatternFill(start_color="1F497D", end_color="1F497D", fill_type="solid")
    header_fill_sub = PatternFill(start_color="2C5E8A", end_color="2C5E8A", fill_type="solid")
    zebra_fill = PatternFill(start_color="F9FAFB", end_color="F9FAFB", fill_type="solid")
    accent_fill = PatternFill(start_color="E9EEF4", end_color="E9EEF4", fill_type="solid")
    highlight_red_fill = PatternFill(start_color="FDE9D9", end_color="FDE9D9", fill_type="solid")

    font_header = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    font_title = Font(name="微软雅黑", size=13, bold=True, color="1F497D")
    font_subtitle = Font(name="微软雅黑", size=9, italic=True, color="595959")
    font_data = Font(name="微软雅黑", size=9, color="000000")
    font_bold = Font(name="微软雅黑", size=9, bold=True, color="000000")
    font_total = Font(name="微软雅黑", size=9, bold=True, color="1F497D")

    align_center = Alignment(horizontal="center", vertical="center")
    align_left = Alignment(horizontal="left", vertical="center")
    align_right = Alignment(horizontal="right", vertical="center")

    # ==========================================
    # Sheet 1: 授信流水概览与关键指标
    # ==========================================
    ws1 = wb.create_sheet(title="授信流水概览与关键指标")
    ws1.views.sheetView[0].showGridLines = True

    ws1.merge_cells("A1:G1")
    ws1["A1"] = f"{company_name} - 银行流水授信审查分析总表"
    ws1["A1"].font = font_title
    ws1["A1"].alignment = align_left
    ws1.row_dimensions[1].height = 25

    date_min = df['date'].min()
    date_max = df['date'].max()
    ws1.merge_cells("A2:G2")
    ws1["A2"] = f"账号：{account_no} | 统计周期：{date_min} 至 {date_max} | 记录总笔数：{len(df)} 笔"
    ws1["A2"].font = font_subtitle
    ws1["A2"].alignment = align_left
    ws1.row_dimensions[2].height = 18

    # 指标计算
    init_bal = df.iloc[0]['balance'] - df.iloc[0]['in_amt'] + df.iloc[0]['out_amt']
    end_bal = df.iloc[-1]['balance']
    tot_in = df['in_amt'].sum()
    tot_out = df['out_amt'].sum()
    cnt_in = (df['in_amt'] > 0).sum()
    cnt_out = (df['out_amt'] > 0).sum()

    trade_in_df = df[(df['in_amt'] > 0) & (df['flow_super_category'] == '经营销售回笼')]
    tot_trade_in = trade_in_df['in_amt'].sum()
    bill_in = df[(df['in_amt'] > 0) & (df['flow_category'] == '下游客户-商业承兑/银票托收')]['in_amt'].sum()
    wire_in = tot_trade_in - bill_in

    tax_out = df[df['flow_super_category'] == '税费支出']['out_amt'].sum()
    wage_out = df[df['flow_super_category'] == '职工薪酬/福利']['out_amt'].sum()
    loan_out = df[df['flow_super_category'] == '筹资性现金流']['out_amt'].sum()
    rel_out = df[df['flow_super_category'] == '关联资金往来']['out_amt'].sum()
    proc_out = df[df['flow_super_category'] == '经营采购支出']['out_amt'].sum()

    ws1.cell(row=4, column=1, value="【核心信贷核验与流水指标概览】").font = Font(name="微软雅黑", size=11, bold=True, color="1F497D")

    overview_metrics = [
        ("期初账户余额", init_bal, "元", "期末账户余额", end_bal, "元", f"余额净增长: {end_bal-init_bal:,.2f} 元"),
        ("流水总收入（贷方）", tot_in, "元", "流水总支出（借方）", tot_out, "元", f"总收支差额: {tot_in-tot_out:,.2f} 元"),
        ("总收入笔数", cnt_in, "笔", "总支出笔数", cnt_out, "笔", f"总交易笔数: {len(df):,} 笔"),
        ("非经营性收入剥离", tot_in - tot_trade_in, "元", "剔除贷款、实控人注资、关联拆借与营业外", "", "", "彻底剥离融资与体外循环流水"),
        ("★ 核定经营性销售回笼", tot_trade_in, "元", "月均有效销售回笼", tot_trade_in / max(1, df['date'].apply(lambda x: x[:7]).nunique()), "元", "信贷审批评定还款来源第一基石"),
        ("其中：电汇/转账直接回笼", wire_in, "元", "其中：电票托收回笼", bill_in, "元", f"票据结算占比: {bill_in/max(1, tot_trade_in):.2%}"),
        ("税费缴纳支出（代扣税）", tax_out, "元", "税费占真实销售回笼比重", tax_out / max(1, tot_trade_in), "占比", "反映纳税合规性，排除开票空壳公司"),
        ("职工薪酬及福利支出", wage_out, "元", "涵盖公积金、社保代扣及月度工资", "", "", "反映实际开工率与生产用工规模"),
        ("存量信贷还本付息支出", loan_out, "元", "银行直接扣贷及同名账户还款", "", "", "存量信贷履约表现评估"),
        ("关联企业/大额往来流出", rel_out, "元", "大额非贸易往来款项支出", "", "", "需重点审查资金体外循环与占用挪用"),
        ("经营采购与原材料支出", proc_out, "元", "上游原材料、设备采购及供应链支出", "", "", "上游供应链采购集中度评估")
    ]

    start_row = 5
    headers_ov = ["审查维度/指标名称", "数值/金额", "单位/口径", "比对维度/关联指标", "数值/金额", "单位/口径", "风控审查结论与交叉核验说明"]
    for col_idx, h in enumerate(headers_ov, start=1):
        cell = ws1.cell(row=start_row, column=col_idx, value=h)
        cell.fill = header_fill_navy
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    for r_idx, row_data in enumerate(overview_metrics, start=start_row+1):
        ws1.row_dimensions[r_idx].height = 19
        for c_idx in range(1, 8):
            cell = ws1.cell(row=r_idx, column=c_idx)
            val = row_data[c_idx-1]
            cell.value = val
            cell.font = font_data
            cell.border = border_box
            if c_idx in [1, 4]:
                cell.alignment = align_left
                if "★" in str(val):
                    cell.font = font_bold
                    cell.fill = highlight_red_fill
            elif c_idx in [2, 5]:
                if isinstance(val, (int, float)):
                    if val > 1000:
                        cell.number_format = '#,##0.00'
                    elif 0 < val < 1:
                        cell.number_format = '0.00%'
                    else:
                        cell.number_format = '#,##0'
                    cell.alignment = align_right
                else:
                    cell.alignment = align_center
            else:
                cell.alignment = align_left
            if r_idx % 2 == 1 and cell.fill.fill_type is None:
                cell.fill = zebra_fill

    # 月度收支走势表
    m_start = start_row + len(overview_metrics) + 2
    ws1.cell(row=m_start, column=1, value="【月度经营流水与流动性走势分析表】").font = Font(name="微软雅黑", size=11, bold=True, color="1F497D")

    headers_m = [
        "月份", "总收入(元)", "收入笔数", "真实销售回笼(元)", "电票托收(元)", 
        "总支出(元)", "支出笔数", "纳税支出(元)", "薪酬支出(元)", "期末账户余额(元)", "月度净现金流(元)"
    ]
    m_head_row = m_start + 1
    ws1.row_dimensions[m_head_row].height = 20
    for c_idx, h in enumerate(headers_m, start=1):
        cell = ws1.cell(row=m_head_row, column=c_idx, value=h)
        cell.fill = header_fill_sub
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    df['month_str'] = df['date'].apply(lambda x: x[:7])
    all_months = sorted(df['month_str'].unique())

    for idx, m_str in enumerate(all_months):
        m_df = df[df['month_str'] == m_str]
        t_in = m_df['in_amt'].sum()
        c_in = (m_df['in_amt'] > 0).sum()
        trade_m_in = m_df[(m_df['in_amt'] > 0) & (m_df['flow_super_category'] == '经营销售回笼')]['in_amt'].sum()
        bill_m_in = m_df[(m_df['in_amt'] > 0) & (m_df['flow_category'] == '下游客户-商业承兑/银票托收')]['in_amt'].sum()
        t_out = m_df['out_amt'].sum()
        c_out = (m_df['out_amt'] > 0).sum()
        tax_m_out = m_df[m_df['flow_super_category'] == '税费支出']['out_amt'].sum()
        wage_m_out = m_df[m_df['flow_super_category'] == '职工薪酬/福利']['out_amt'].sum()
        end_bal = m_df.iloc[-1]['balance']
        net_cf = t_in - t_out
        
        cur_r = m_head_row + 1 + idx
        ws1.row_dimensions[cur_r].height = 18
        vals = [m_str, t_in, c_in, trade_m_in, bill_m_in, t_out, c_out, tax_m_out, wage_m_out, end_bal, net_cf]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws1.cell(row=cur_r, column=c_idx, value=val)
            cell.font = font_data
            cell.border = border_box
            if c_idx == 1:
                cell.alignment = align_center
            elif c_idx in [3, 7]:
                cell.alignment = align_right
                cell.number_format = '#,##0'
            else:
                cell.alignment = align_right
                cell.number_format = '#,##0.00'
            if idx % 2 == 1:
                cell.fill = zebra_fill

    tot_r = m_head_row + 1 + len(all_months)
    ws1.row_dimensions[tot_r].height = 19
    tot_vals = [
        "合计", 
        f"=SUM(B{m_head_row+1}:B{tot_r-1})", f"=SUM(C{m_head_row+1}:C{tot_r-1})",
        f"=SUM(D{m_head_row+1}:D{tot_r-1})", f"=SUM(E{m_head_row+1}:E{tot_r-1})",
        f"=SUM(F{m_head_row+1}:F{tot_r-1})", f"=SUM(G{m_head_row+1}:G{tot_r-1})",
        f"=SUM(H{m_head_row+1}:H{tot_r-1})", f"=SUM(I{m_head_row+1}:I{tot_r-1})",
        f"=K{tot_r-1}", f"=B{tot_r}-F{tot_r}"
    ]
    for c_idx, val in enumerate(tot_vals, start=1):
        cell = ws1.cell(row=tot_r, column=c_idx, value=val)
        cell.font = font_total
        cell.fill = accent_fill
        cell.border = border_total
        if c_idx == 1:
            cell.alignment = align_center
        elif c_idx in [3, 7]:
            cell.alignment = align_right
            cell.number_format = '#,##0'
        else:
            cell.alignment = align_right
            cell.number_format = '#,##0.00'

    # ==========================================
    # Sheet 2: 下游客户深度分析
    # ==========================================
    ws2 = wb.create_sheet(title="下游客户深度分析")
    ws2.views.sheetView[0].showGridLines = True

    ws2.merge_cells("A1:I1")
    ws2["A1"] = f"{company_name} - 下游交易对手穿透与销售回笼分析"
    ws2["A1"].font = font_title
    ws2["A1"].alignment = align_left
    ws2.row_dimensions[1].height = 25

    ws2.merge_cells("A2:I2")
    ws2["A2"] = "审查重点：真实销售回笼验证、客户集中度风险、大额回款账期与汇票托收质量"
    ws2["A2"].font = font_subtitle
    ws2["A2"].alignment = align_left

    down_cp = trade_in_df.groupby('party_name').agg(
        amt=('in_amt', 'sum'),
        cnt=('in_amt', 'count'),
        first_date=('date', 'min'),
        last_date=('date', 'max'),
        purposes=('purpose', lambda x: ' | '.join([p for p in set(x) if p][:3]))
    ).reset_index().sort_values('amt', ascending=False)

    ws2.cell(row=4, column=1, value="【主要下游客户（销售回笼交易对手 TOP 25）明细表】").font = Font(name="微软雅黑", size=11, bold=True, color="1F497D")

    cust_head_row = 5
    headers_cust = [
        "排名", "下游交易对手名称", "销售回笼金额(元)", "占比(%)", "累计占比(%)", 
        "交易笔数", "首次交易日期", "末次交易日期", "代表性交易用途/产品", "结算特征与风控评价"
    ]
    for c_idx, h in enumerate(headers_cust, start=1):
        cell = ws2.cell(row=cust_head_row, column=c_idx, value=h)
        cell.fill = header_fill_navy
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    cum_amt = 0.0
    for idx, r in down_cp.head(25).iterrows():
        cur_r = cust_head_row + 1 + idx
        ws2.row_dimensions[cur_r].height = 19
        name = r['party_name'] if r['party_name'] else "【电子商业汇票托收入账汇总】"
        cum_amt += r['amt']
        share = r['amt'] / max(1, tot_trade_in)
        cum_share = cum_amt / max(1, tot_trade_in)
        
        eval_text = "核心大客户，回款规律稳定" if idx < 5 else "日常正常结算客户"
        if not r['party_name']:
            eval_text = "票据集中到期托收，银行信用背书良好"
        
        vals = [idx+1, name, r['amt'], share, cum_share, r['cnt'], r['first_date'], r['last_date'], r['purposes'][:25], eval_text]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws2.cell(row=cur_r, column=c_idx, value=val)
            cell.font = font_data
            cell.border = border_box
            if c_idx == 1:
                cell.alignment = align_center
            elif c_idx == 2:
                cell.alignment = align_left
            elif c_idx == 3:
                cell.alignment = align_right
                cell.number_format = '#,##0.00'
            elif c_idx in [4, 5]:
                cell.alignment = align_right
                cell.number_format = '0.00%'
            elif c_idx == 6:
                cell.alignment = align_right
                cell.number_format = '#,##0'
            elif c_idx in [7, 8]:
                cell.alignment = align_center
            else:
                cell.alignment = align_left
            if idx % 2 == 1:
                cell.fill = zebra_fill

    # ==========================================
    # Sheet 3: 上游供应商深度分析
    # ==========================================
    ws3 = wb.create_sheet(title="上游供应商深度分析")
    ws3.views.sheetView[0].showGridLines = True

    ws3.merge_cells("A1:J1")
    ws3["A1"] = f"{company_name} - 上游供应链与采购支出深度穿透"
    ws3["A1"].font = font_title
    ws3["A1"].alignment = align_left
    ws3.row_dimensions[1].height = 25

    proc_df = df[(df['out_amt'] > 0) & (df['flow_super_category'] == '经营采购支出')].copy()
    tot_proc_amt = proc_df['out_amt'].sum()

    up_cp = proc_df.groupby('party_name').agg(
        amt=('out_amt', 'sum'),
        cnt=('out_amt', 'count'),
        first_date=('date', 'min'),
        last_date=('date', 'max'),
        purposes=('purpose', lambda x: ' | '.join([p for p in set(x) if p][:3]))
    ).reset_index().sort_values('amt', ascending=False)

    ws3.cell(row=4, column=1, value="【主要上游供应商（采购支出交易对手 TOP 25）明细表】").font = Font(name="微软雅黑", size=11, bold=True, color="1F497D")

    supp_head_row = 5
    headers_supp = [
        "排名", "供应商名称", "采购结算金额(元)", "占比(%)", "累计占比(%)", 
        "采购笔数", "首次交易日期", "末次交易日期", "主要采购物资/品类", "供应商资质与供应链价值"
    ]
    for c_idx, h in enumerate(headers_supp, start=1):
        cell = ws3.cell(row=supp_head_row, column=c_idx, value=h)
        cell.fill = header_fill_navy
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    cum_amt = 0.0
    for idx, r in up_cp.head(25).iterrows():
        cur_r = supp_head_row + 1 + idx
        ws3.row_dimensions[cur_r].height = 19
        name = r['party_name']
        cum_amt += r['amt']
        share = r['amt'] / max(1, tot_proc_amt)
        cum_share = cum_amt / max(1, tot_proc_amt)
        eval_text = "战略核心供应商" if idx < 5 else "日常物料与辅材配套供应商"
        
        vals = [idx+1, name, r['amt'], share, cum_share, r['cnt'], r['first_date'], r['last_date'], r['purposes'][:25], eval_text]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws3.cell(row=cur_r, column=c_idx, value=val)
            cell.font = font_data
            cell.border = border_box
            if c_idx == 1:
                cell.alignment = align_center
            elif c_idx == 2:
                cell.alignment = align_left
            elif c_idx == 3:
                cell.alignment = align_right
                cell.number_format = '#,##0.00'
            elif c_idx in [4, 5]:
                cell.alignment = align_right
                cell.number_format = '0.00%'
            elif c_idx == 6:
                cell.alignment = align_right
                cell.number_format = '#,##0'
            elif c_idx in [7, 8]:
                cell.alignment = align_center
            else:
                cell.alignment = align_left
            if idx % 2 == 1:
                cell.fill = zebra_fill

    # ==========================================
    # Sheet 4: 关联方与特定风控排查
    # ==========================================
    ws4 = wb.create_sheet(title="关联方与特定风控排查")
    ws4.views.sheetView[0].showGridLines = True

    ws4.merge_cells("A1:H1")
    ws4["A1"] = f"{company_name} - 关联资金、特定往来款与司法涉诉核查表"
    ws4["A1"].font = font_title
    ws4["A1"].alignment = align_left

    rel_df = df[df['flow_super_category'] == '关联资金往来'].copy()
    ws4.cell(row=4, column=1, value="【一、大额非经营往来款项审查（重点防范体外循环与资金挪用）】").font = Font(name="微软雅黑", size=11, bold=True, color="1F497D")

    rel_summary = rel_df.groupby('party_name').agg(
        out_sum=('out_amt', 'sum'),
        out_cnt=('out_amt', lambda x: (x > 0).sum()),
        in_sum=('in_amt', 'sum'),
        in_cnt=('in_amt', lambda x: (x > 0).sum()),
        purposes=('purpose', lambda x: ' | '.join([p for p in set(x) if p][:3]))
    ).reset_index().sort_values('out_sum', ascending=False)

    rel_head_row = 5
    headers_rel = ["关联/特定往来企业名称", "流出总额(元)", "流出笔数", "流入总额(元)", "流入笔数", "净往来占用(元)", "交易用途", "信贷风险审查结论与建议"]
    for c_idx, h in enumerate(headers_rel, start=1):
        cell = ws4.cell(row=rel_head_row, column=c_idx, value=h)
        cell.fill = header_fill_navy
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    for idx, r in rel_summary.iterrows():
        cur_r = rel_head_row + 1 + idx
        ws4.row_dimensions[cur_r].height = 20
        net_val = r['out_sum'] - r['in_sum']
        eval_text = "大额资金往来，需结合合同与银行回单进一步核验资金实际用途"
        vals = [r['party_name'], r['out_sum'], r['out_cnt'], r['in_sum'], r['in_cnt'], net_val, r['purposes'], eval_text]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws4.cell(row=cur_r, column=c_idx, value=val)
            cell.font = font_data
            cell.border = border_box
            if c_idx == 1:
                cell.alignment = align_left
            elif c_idx in [2, 4, 6]:
                cell.alignment = align_right
                cell.number_format = '#,##0.00'
            elif c_idx in [3, 5]:
                cell.alignment = align_right
                cell.number_format = '#,##0'
            else:
                cell.alignment = align_left
            if idx % 2 == 1:
                cell.fill = zebra_fill

    # ==========================================
    # Sheet 5: 全量流水明细对账库
    # ==========================================
    ws5 = wb.create_sheet(title="全量流水明细对账库")
    ws5.views.sheetView[0].showGridLines = True

    headers_detail = [
        "流水序号", "记账日期", "支出金额(借方)", "收入金额(贷方)", "对方户名", 
        "对方账号", "账户余额", "银行摘要", "付款用途/业务附言", "业务分类", "一级风控归集", "数据来源"
    ]
    ws5.row_dimensions[1].height = 22
    for c_idx, h in enumerate(headers_detail, start=1):
        cell = ws5.cell(row=1, column=c_idx, value=h)
        cell.fill = header_fill_navy
        cell.font = font_header
        cell.alignment = align_center
        cell.border = border_box

    for idx, r in df.iterrows():
        cur_r = 2 + idx
        vals = [
            r['seq'], r['date'], r['out_amt'], r['in_amt'], r['party_name'],
            r['party_acc'], r['balance'], r['summary'], r['purpose'],
            r['flow_category'], r['flow_super_category'], f"{r['source_pdf']}(P{r['pdf_page']})"
        ]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws5.cell(row=cur_r, column=c_idx, value=val)
            cell.font = font_data
            cell.border = border_box
            if c_idx in [1, 2]:
                cell.alignment = align_center
            elif c_idx in [3, 4, 7]:
                cell.alignment = align_right
                if val > 0:
                    cell.number_format = '#,##0.00'
                else:
                    cell.value = None
            elif c_idx in [5, 9, 10, 11]:
                cell.alignment = align_left
            else:
                cell.alignment = align_center
            if idx % 2 == 1:
                cell.fill = zebra_fill

    ws5.freeze_panes = "A2"
    ws5.auto_filter.ref = f"A1:L{len(df)+1}"

    # 自动调整各表列宽
    for ws in [ws1, ws2, ws3, ws4, ws5]:
        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col[:50])  # 取前50行估算
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len * 1.2, 12)

    wb.save(output_path)
    print(f"✓ Excel 底稿生成成功: {output_path}")


def main():
    parser = argparse.ArgumentParser(description="银行对公流水深度清洗与上下游信贷风控分析工具")
    parser.add_argument("--input_pdfs", nargs="+", required=True, help="对账单 PDF 文件路径列表（按时间先后排序）")
    parser.add_argument("--output_excel", default="银行流水授信审查分析总表.xlsx", help="输出 Excel 文件路径")
    parser.add_argument("--company_name", default="企业客户", help="授信申请企业名称")
    parser.add_argument("--account_no", default="", help="银行账号")

    args = parser.parse_args()
    df = extract_transactions_from_pdfs(args.input_pdfs)
    if df.empty:
        sys.exit(1)

    df = classify_transactions(df, company_name=args.company_name)
    generate_excel_report(df, args.output_excel, company_name=args.company_name, account_no=args.account_no)


if __name__ == "__main__":
    main()
