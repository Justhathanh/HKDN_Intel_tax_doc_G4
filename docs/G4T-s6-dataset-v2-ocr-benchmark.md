# Sprint 6: Dataset V2 acceptance / OCR benchmark

## Scope and reproduction

The three user-generated synthetic A/B/C packs (seed 42, n=3, profile 2.0) contain 323 input artifacts each. Their upload ZIPs match the local downloaded ZIPs byte-for-byte; each input is also checked against the SHA-256 in the full ZIP dataset index. Only use the full ZIP for expected scalar fields and matching paths. No expected field is fed to the OCR engine/parser; no real taxpayer data or external OCR provider is required.

- A: `thtax-company-a-s42-n3-53b1298cc6`
- B: `thtax-company-b-s42-n3-7812250d54`
- C: `thtax-company-c-s42-n3-6eaa988a6b`

Run inside the backend container with Vietnamese/English Tesseract installed, a mounted directory containing the three full and upload ZIP pairs, and a writable QA output directory. Keep cache directories separate for different OCR configurations. No upload or report belongs in Git.

```sh
python -m scripts.benchmark_dataset_v2 --root /qa --output /qa/report.json --cache /qa/ocr-cache --per-type 999
```

`--per-type 1` measures a repeatable stratified sample for each company, input format and type. `--refresh-header` reuses primary OCR evidence from the identical preprocessing/engine configuration and executes only the newly added sparse header retry. Field exactness uses Unicode NFC, whitespace/case normalization, and Decimal equality for money. Classification, complete-document accuracy and negative outcomes are separate metrics. Mixed, unknown, unsupported XML, duplicate, malformed, wrong-entity and limit-only cases are not included in positive field accuracy. Wrong-entity and cross-client authorization are checked in the isolated browser workflow.

## Baseline and intermediate results

| Scope | Before | After initial OCR/parser fix |
|---|---:|---:|
| OCR sampled scalar fields (51 files) | 331/642 (51.6%) | 549/642 (85.5%) |
| OCR sampled classification | 45/51 | 51/51 |
| PDF text-layer scalar fields | 2640/2640 | 2640/2640 |
| XML scalar fields | 798/798 | 798/798 |
| Mixed classification | 30/60 | 60/60 |
| Unknown classification | 60/60 | 60/60 |
| Unsupported XML rejected with correct code | 126/126 | 126/126 |

The initial full OCR run used 378 score-eligible images/scans. This was 4081/4860 exact scalar fields, 378/378 correct document types and 4/378 exact documents. The most frequent remaining mistakes were Vietnamese diacritics in party names and unread invoice header identifiers; a bounded header OCR retry improves the latter. The strict accuracy metric does not treat omitted diacritics as exact and does not substitute party master data or ground truth.

## Validation and UI

All 30 supplied business-invalid samples are now detected for their expected reason: 12 invalid tax-ID samples, 6 unsupported VAT-rate samples, 6 missing buyer name samples, and 6 negative quantity samples. The rate list is the application's supported values (not a legal certification). Signed adjustment amounts/quantity are retained rather than silently dropped; ordinary invoice negative quantity is a blocking check. An unknown type remains reviewable instead of being automatically rejected due to OCR uncertainty. Mixed documents cannot be accepted. Unsupported XML uses `xml_unsupported_variant`, not `unrelated_document`.

The opt-in `tests/test_dataset_localhost_acceptance.py` test starts isolated Docker API/worker and Vite with a separate test database. It uploads actual files through the browser for all three requesters, tests invalid and unsupported files, mixed and unknown, company ownership and cross-tenant denial, review/manager approval, JSON and Google Sheets mock; this does not verify live Google OAuth. Neither the user's running database nor production is changed.

## Final measured results

| Final measure | Result |
|---|---:|
| Input manifest SHA-256 checks | 969/969 |
| OCR sampled field exactness, same 51 files | 555/642 (86.4%), baseline 51.6% |
| OCR full field exactness, 378 files | 4263/4860 (87.7%) |
| OCR full classification | 378/378 (100%) |
| PNG field exactness | 2053/2304 (89.1%) |
| JPG field exactness | 1999/2304 (86.8%) |
| Scanned PDF field exactness | 211/252 (83.7%) |
| Critical identifiers, MSTs, dates, currency and amounts | 3276/3312 (98.9%) |
| Invoice numbers | 234/234 (100%) |
| Invoice form | 302/306 (98.7%) |
| Seller and buyer tax codes | 742/756 (98.1%) |
| Complete OCR document exactness | 15/378 (4.0%) |
| XML field exactness | 798/798 (100%) |
| Digital PDF field exactness | 2640/2640 (100%) |
| Mixed / unknown classifications | 60/60 each |
| Unsupported XML | 126/126 |
| Business-invalid checks | 30/30 |

The critical subset comprises receipt/reference identifier, seller/buyer tax ID, invoice form/series/number, issue date, currency, net/tax/gross, PIT income and withholding tax. Remaining mistakes: especially accented Vietnamese names (seller name 38/378 exact, buyer name 201/378 exact), addresses and a small number of tax IDs/totals. These are not counted as correct by accent-folding. The low whole-document exactness is why unconstrained auto-approval or a claim of complete production OCR acceptance is unsafe. Keep manual review and ownership checks enabled.

Final targeted backend + isolated localhost browser: **151 passed, 4 skipped, 1 warning**. Frontend Vite build succeeded. User-facing local stack was not restarted or deployed. All calculations and reports remain local; the opt-in real Google Sheets provider is not part of this test.
