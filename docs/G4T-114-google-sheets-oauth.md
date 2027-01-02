# Google Sheets OAuth (local acceptance)

1. Google Cloud Console: create/select a project, enable Google Sheets API and Google Drive API.
2. Configure Google Auth Platform branding and Audience (External / Testing for a demo; add the test Google accounts). Create a **Web application** OAuth client and register the exact redirect URI `http://localhost:5173/exports`.
3. In the private local .env (never commit), set GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REDIRECT_URI, GOOGLE_OAUTH_ENCRYPTION_KEY and GOOGLE_SHEETS_MOCK=0. Generate the encryption key using `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep the key stable and private.
4. Rebuild api/frontend; database migration runs on API startup. Sign in as a requester, go to Exports, choose Google Sheets and Link Google. Complete the Google consent screen. No THTAX password is sent to Google.
5. Choose approved batch, create new spreadsheet, click Open Google Sheet. Check approved_documents and page_text. Append to the previous spreadsheet for the same requester, client, entity, engagement and Google identity. No row duplicates on repeat export.
6. Unlink removes the encrypted local grant; the existing spreadsheet remains in Google Drive. Reconnect the same Google identity to append to prior sheets. Google account Permissions can be revoked in Google account settings.

The application requests drive.file (specific files used by the app), openid and email, not broad Drive access. OAuth grants are linked to an authenticated THTAX account and encrypted at rest. Testing-mode refresh tokens may expire, requiring reconnect. Mock mode is not a live export. Do not mark live acceptance complete until the actual sheet opens under the authorized requester and contains the reconciled values.
