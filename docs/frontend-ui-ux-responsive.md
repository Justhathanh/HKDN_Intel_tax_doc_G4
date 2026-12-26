# Frontend UI/UX responsive
Base: origin/main at f5aec22ce34948959913cfebe1bbb458512c32f3.

## Scope
- Login: properly spaced, labelled inputs; remove repetitive technical guidance.
- Dashboard and customers: replace technical source tags with meaningful counts/labels.
- Header: Dashboard breadcrumb; account dropdown shows real `/me` identity and roles with the existing logout action.
- Mobile: hamburger drawer (close/backdrop/Escape); labelled cards for data-table rows below 901px; shared responsive form styles.
- Search: explicit submit button/Enter, clear, case- and accent-insensitive multi-word filter on customer, document, processing history, engagement, Reviewer, Manager and export lists.
- Keep permission menus, review/approval/export transitions and API calls unchanged. Do not suppress real error or validation states.

## Search scope
The current submissions and review-queue endpoints do not expose full-text search; these lists filter the current loaded page only. Processing history filters its loaded jobs; approval/export filter the selected batch. Customer and engagement lists filter the returned authorized records. The UI states the scope where it is restricted. Changing a review/approval search clears selected document IDs so the user cannot unintentionally submit hidden selections.

## Verification
- `npm ci`: passed.
- `node --test tests/classification.test.mjs tests/search.test.mjs`: 16 passed, 0 failed.
- `npm run build`: passed. Existing duplicate label keys and bundle-size warnings remain.
- Chromium UI smoke test using intercepted mock API responses (not an integration test): login, hamburger/focus/close, account/Escape, dashboard breadcrumb, client/document/review search, clear, selection reset, desktop tables and mobile cards. No page-level horizontal overflow for customer list at 320, 390, 768 and 1440px, and document/review lists at 390px.

## Manual integration checklist
1. Start the real API/DB/worker and frontend; log in with a demo Requester, Reviewer and Manager.
2. At desktop width and in DevTools device emulation (390px and 768px), verify navigation, account dropdown, logout, tables/cards, upload preview and forms.
3. Search existing records by name (with/without accents), identifier and clear. Confirm paging and scope, and that the original server data and permissions are unchanged.
4. Verify review selection, submission to Manager, approval, and export against the live Backend.

Other work branches can change the same screens (especially G4T-100, G4T-104, G4T-108). Reconcile conflicts against the merged main branch when integrating; the patch is intended for the listed base, not for wholesale replacement of another feature branch.
