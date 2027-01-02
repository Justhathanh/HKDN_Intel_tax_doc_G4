"""Measure genuine Dataset V2 upload bytes against the corresponding full Ground Truth ZIP.
Run with real Tesseract in the backend container. No fixture OCR or ground truth passed to parsers.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import unicodedata
from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile

from app.document_validation import document_findings
from app.field_validation import validate_fields
from app.ocr_handler import OcrPageResult, render_pdf_pages_to_png, run_ocr_on_image_bytes, recover_invoice_header, missing_invoice_header_fields
from app.ocr_preprocessing import preprocess_image_bytes
from app.ocr_invoice_parser import parse_invoice_ocr_results, parse_invoice_pdf_text_results
from app.pdf_text import extract_pdf_text
from app.xml_parser import XmlParseError, parse_invoice_xml

MONEY_FIELDS = {'net_total', 'tax_total', 'gross_total', 'taxable_income', 'tax_withheld'}

def read_csv(z, name):
    return list(csv.DictReader(io.StringIO(z.read(name).decode('utf-8-sig'))))

def equal(field, expected, observed):
    if observed is None:
        return False
    if field in MONEY_FIELDS:
        try:
            return Decimal(str(expected)) == Decimal(str(observed))
        except InvalidOperation:
            return False
    def normalize(value):
        return ' '.join(unicodedata.normalize('NFC', str(value)).casefold().split())
    return normalize(expected) == normalize(observed)

def assess(result, expected):
    values = {field.field_name: field.normalized_value for field in result.fields}
    gt = {k: v for k, v in expected.items() if v is not None and not k.endswith('_json')}
    wrong = {k: {'expected': v, 'observed': values.get(k)} for k, v in gt.items() if not equal(k, v, values.get(k))}
    return len(gt), wrong

def run(root, pattern, output, per_type, cache_dir, refresh_header=False):
    records = []; stats = defaultdict(Counter)
    for full in sorted(root.rglob(pattern)):
        if full.name.endswith('-upload.zip'):
            continue
        upload = full.with_name(full.stem + '-upload.zip')
        if not upload.exists():
            raise FileNotFoundError(upload)
        with ZipFile(full) as ground, ZipFile(upload) as inputs:
            index = {r['sample_id']: r for r in read_csv(ground, 'dataset/dataset_index.csv')}
            expected = read_csv(ground, 'dataset/expected.csv')
            manifest = json.loads(inputs.read('manifest.json'))
            tax = {'a':'9911112222','b':'9922223333','c':'9933334444-002'}[full.name.split('-')[2]]
            counts = Counter(); verified = 0
            for row in expected:
                ix=index.get(row['sample_id'])
                if not ix or not ix['input_path']:
                    continue
                path=ix['input_path']; data=inputs.read(path)
                if hashlib.sha256(data).hexdigest()!=ix['sha256']:
                    raise ValueError(f'Checksum mismatch: {path}')
                verified+=1
                typ=row['expected_system_type']; gt=json.loads(row['ground_truth_json'] or '{}')
                ext=Path(path).suffix.lower(); case=row['case']; mode=None
                if row['expected_error']=='xml_unsupported_variant':
                    s=stats['unsupported_xml'];s['documents']+=1
                    try: parse_invoice_xml(data,tax)
                    except XmlParseError as e: s['classification_correct']+=e.code=='xml_unsupported_variant'
                    continue
                if case.startswith('business_invalid'):
                    code = row['expected_error']
                    try:
                        if ext == '.xml':
                            negative = parse_invoice_xml(data, tax); findings = document_findings(negative)
                        else:
                            negative = parse_invoice_pdf_text_results(extract_pdf_text(data).pages); findings = negative.findings
                        problems = {f['rule_code'] for f in findings if f['status'] == 'failed'} | {
                            f.rule_code + ':' + f.field_name for f in validate_fields(negative.fields, document_type='tax_invoice') if f.blocking}
                    except XmlParseError as error:
                        problems = {error.code}
                    targets = {
                        'invalid_tax_code': {'tax_id_format:seller_tax_id', 'required_present:seller_tax_id', 'tax_id_format:buyer_tax_id', 'required_present:buyer_tax_id'},
                        'invalid_vat_rate': {'vat_rate_supported:vat_rate'},
                        'missing_buyer_name': {'buyer_identity_complete', 'required_present:buyer_name'},
                        'negative_qty': {'line_quantity_non_negative'},
                    }
                    bucket = stats['business_invalid']; bucket['documents'] += 1
                    detected = bool(targets.get(code, set()) & problems)
                    bucket['classification_correct'] += detected
                    records.append({'pack':full.name, 'file':path, 'mode':'business_invalid', 'type':code, 'predicted':sorted(problems), 'fields':0, 'wrong':{} if detected else {'expected_error':code}})
                    continue
                if row['expected']!='extract':
                    if case in ('mixed_pack','unknown') and ext=='.pdf':
                        p=extract_pdf_text(data); r=parse_invoice_pdf_text_results(p.pages)
                        s=stats[case]; s['documents']+=1;s['classification_correct']+=r.document_type==('MIXED' if case=='mixed_pack' else 'unknown')
                    continue
                if ext=='.xml':
                    mode='xml'; r=parse_invoice_xml(data,tax); form=r.field('invoice_form')
                    predicted={'1':'tax_invoice','2':'sales_invoice'}.get(form.normalized_value if form else None,'unknown'); typ=typ or 'tax_invoice'
                elif ext=='.pdf' and case!='pdf_scan':
                    p=extract_pdf_text(data)
                    if not p.ocr_pages: mode='pdf_text';r=parse_invoice_pdf_text_results(p.pages);predicted=r.document_type
                if mode is None and (ext in ('.png','.jpg','.jpeg') or ext=='.pdf'):
                    mode='ocr_scan' if ext=='.pdf' else 'ocr_'+ext[1:]
                    key=(mode,typ)
                    if counts[key]>=per_type:continue
                    counts[key]+=1
                    cache=cache_dir/(hashlib.sha256(data).hexdigest()+'.json')
                    if cache.exists():
                        pages=[OcrPageResult(**x) for x in json.loads(cache.read_text(encoding='utf-8'))]
                        if refresh_header:
                            missing = [p for p in pages if missing_invoice_header_fields(p.lines) and not (p.preprocess_metadata or {}).get('benchmark_header_refreshed')]
                            if missing:
                                rendered = render_pdf_pages_to_png(data,[p.page_number for p in missing]) if ext=='.pdf' else {1:data}
                                for page in missing:
                                    recover_invoice_header(preprocess_image_bytes(rendered[page.page_number],page_number=page.page_number).working_image,page)
                                    page.preprocess_metadata={**(page.preprocess_metadata or {}),'benchmark_header_refreshed':True}
                                cache.write_text(json.dumps([asdict(p) for p in pages],ensure_ascii=False),encoding='utf-8')
                    else:
                        if ext=='.pdf':
                            p=extract_pdf_text(data); rendered=render_pdf_pages_to_png(data,p.ocr_pages)
                            pages=[run_ocr_on_image_bytes(v,page_number=k) for k,v in rendered.items()]
                        else:pages=[run_ocr_on_image_bytes(data)]
                        cache.write_text(json.dumps([asdict(p) for p in pages],ensure_ascii=False),encoding='utf-8')
                    r=parse_invoice_ocr_results(pages);predicted=r.document_type
                if mode is None:continue
                n,wrong=assess(r,gt); s=stats[mode]; s['documents']+=1;s['classification_correct']+=predicted==typ;s['fields']+=n;s['correct_fields']+=n-len(wrong);s['exact_documents']+=not wrong and predicted==typ
                records.append({'pack':full.name,'file':path,'mode':mode,'type':typ,'predicted':predicted,'fields':n,'wrong':wrong})
            print(full.name,'verified:',verified,flush=True)
    report={'metrics':{m:dict(s) for m,s in stats.items()},'records':records}
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report['metrics'],indent=2),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--pattern',default='thtax-company-*-s42-n3-*.zip')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--cache',type=Path,required=True)
    parser.add_argument('--per-type',type=int,default=1)
    parser.add_argument('--refresh-header',action='store_true',help='Reuse same primary OCR evidence, rerun only newly added header recovery')
    args=parser.parse_args();args.cache.mkdir(parents=True,exist_ok=True)
    run(args.root,args.pattern,args.output,args.per_type,args.cache,args.refresh_header)
