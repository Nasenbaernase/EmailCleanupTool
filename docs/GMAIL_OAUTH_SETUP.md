# Gmail API OAuth 2.0 setup (beginner guide)

This guide walks through creating a **Desktop** OAuth client so Email Cleanup Tool can sign in with Google’s official consent screen.

You do **not** need this guide for Demo Mode or IMAP.

Google’s Cloud Console labels change from time to time. Where the new **Google Auth Platform** names differ from the older **APIs & Services** names, both are listed.

---

## What you will create

| File | Purpose | Keep private? |
| --- | --- | --- |
| `credentials.json` | Desktop OAuth client ID + secret. Identifies *this app* to Google. | Yes |
| `token.json` | Created after you sign in. Lets the app refresh access without asking every time. | Yes |

Neither file belongs in git, email, or a shared zip. This project’s `.gitignore` already excludes them.

---

## 1. Create a free Google Cloud project

1. Open [https://console.cloud.google.com/](https://console.cloud.google.com/) and sign in with the **same Gmail account** you want to clean.
2. In the top bar, click the project picker (it may say **Select a project**).
3. Click **New project**.
4. Project name: `Email Cleanup Tool` (any name is fine).
5. Leave Organization as-is for a personal Gmail account.
6. Click **Create** and wait until the project is selected in the top bar.

A personal Google account can create a project at no charge. You do not need a paid Cloud billing account for this desktop sign-in.

---

## 2. Enable the Gmail API

1. Open the API library: [https://console.cloud.google.com/apis/library/gmail.googleapis.com](https://console.cloud.google.com/apis/library/gmail.googleapis.com)  
   Or: hamburger menu → **APIs & Services** → **Library** → search **Gmail API**.
2. Click **Gmail API**.
3. Click **Enable**.
4. Wait until the page shows that the API is enabled for your project.

Enable only the Gmail API. You do not need Drive, Calendar, or other APIs.

---

## 3. Configure the OAuth consent screen

The consent screen is the Google page that asks “Allow Email Cleanup Tool to access your mailbox?”

### 3a. Open the consent / Auth Platform pages

**New Console (Google Auth Platform):**

1. Hamburger menu → **Google Auth Platform** (or visit [https://console.cloud.google.com/auth/overview](https://console.cloud.google.com/auth/overview)).
2. If you see **Get started**, click it.

**Older Console:**

1. Hamburger menu → **APIs & Services** → **OAuth consent screen**.

### 3b. App information

1. **App name:** `Email Cleanup Tool`
2. **User support email:** your Gmail address
3. Click **Next** / **Save and continue**

### 3c. Audience: External + Testing

1. Choose **External** (personal Gmail accounts are not inside a Google Workspace organization).  
   - **Internal** is only for accounts that belong to a Workspace organization you administer.
2. Leave **Publishing status** as **Testing**.  
   - **Testing** lets a personal Gmail account use OAuth **without** Google’s public app-verification review.  
   - Only addresses listed as **Test users** can sign in while the app is in Testing.  
   - You do **not** need to publish the app or submit it for verification for your own mailbox.
3. Click **Save and continue** if the wizard asks.

### 3d. Add yourself as a Test user

This step is required in Testing mode.

1. Open **Audience** (Google Auth Platform) or **OAuth consent screen → Test users** (older Console).
2. Click **Add users**.
3. Type the Gmail address you will clean, for example `you@gmail.com`.
4. Click **Save**.

If this address is missing, Google shows **Access blocked: This app’s request is invalid** or **Access blocked: email-cleanup-tool has not completed the Google verification process**. Add the address as a Test user and try again.

### 3e. Scopes (optional on the consent screen)

The app requests scopes at sign-in time. You may also add them under **Data Access** / **Scopes**:

| Scope | When the app uses it |
| --- | --- |
| `https://www.googleapis.com/auth/gmail.modify` | Default. Lets the app list Spam/Inbox and **Move to Trash**. |
| `https://mail.google.com/` | Required only for **Permanently Delete**. Google documents this as the scope that can immediately and permanently delete messages, bypassing Trash. `gmail.modify` cannot do that. |

If you stay on **Move to Trash** (the default), the narrower `gmail.modify` scope is enough. If you choose permanent delete, the app asks you to sign in again with `https://mail.google.com/`.

### 3f. Contact email

1. Enter your Gmail address as the developer contact.
2. Finish the wizard (**Save and continue** / **Back to dashboard**).

---

## 4. Create a Desktop OAuth client and download `credentials.json`

1. Open Clients:  
   - New Console: **Google Auth Platform → Clients** → [https://console.cloud.google.com/auth/clients](https://console.cloud.google.com/auth/clients)  
   - Older Console: **APIs & Services → Credentials**
2. Click **Create client** (or **Create credentials → OAuth client ID**).
3. **Application type:** **Desktop app**.  
   Do **not** choose Web application, Android, iOS, or TV. This program runs on your computer and listens on a local port for Google’s redirect.
4. Name: `Email Cleanup Tool Desktop`
5. Leave **Use this client for an AI-powered agent** unchecked.
6. Click **Create**.
7. In the confirmation dialog, click **Download JSON**.  
   The file is often named `client_secret_….apps.googleusercontent.com.json`.
8. Move it to a private folder and rename it to `credentials.json` if you like. The app’s **Browse…** button accepts any filename.

The JSON contains a client id and client secret. It cannot read mail by itself, but treat it as a secret.

---

## 5. Install the optional Python packages

From the unzipped project folder:

```bash
pip install -r requirements-oauth.txt
```

That installs:

- `google-api-python-client`
- `google-auth-oauthlib`
- `google-auth-httplib2`

Demo Mode and IMAP do not need these packages.

---

## 6. Sign in from the desktop app

1. Start the app: `python -m email_cleanup_tool`
2. Click **Connect / Account**.
3. Mode: **Gmail API (OAuth 2.0)**.
4. Click **Browse…** and select your `credentials.json`.
5. Choose **Spam** or **Inbox**.
6. Click **Connect**.
7. A browser window opens on Google’s consent screen.
8. Pick the Gmail account you added as a Test user.
9. If Google shows **Google hasn’t verified this app**, click **Continue** (this is expected in Testing mode for your own project).
10. Review the requested permission and click **Allow**.
11. The browser shows a success page. Return to the desktop app.

The app writes `token.json` next to `credentials.json`. Later launches reuse that token until it expires or you delete it.

---

## 7. Common gotchas

### Access blocked / app not verified

- Confirm the Gmail address is listed under **Test users**.
- Confirm you signed into the browser with that same address.
- Confirm the Cloud project is the one where you created the Desktop client.

### “invalid_client” or “unauthorized_client”

- The JSON must be a **Desktop app** client, not a Web client.
- Download the JSON again if the file was edited or truncated.

### Permanent delete fails after a Trash-only sign-in

Permanent delete needs `https://mail.google.com/`. Choose **Permanently Delete**, confirm, and complete the second consent screen if the app asks.

### Tokens expire after 7 days

While the consent screen stays in **Testing**, Google expires refresh tokens after about **7 days**. When that happens:

1. Delete `token.json`.
2. Connect again and approve the consent screen.

That weekly re-login is normal for a personal Testing project. You do not need to publish the app to keep using it yourself.

### Browser does not open

- Allow the app to open your default browser.
- Temporarily disable a strict firewall that blocks `localhost` redirects.
- Run the app from a normal user account (not a locked-down remote session without a browser).

### Workspace / school accounts

An administrator may block Gmail API access or restricted scopes. Use a personal Gmail account, or ask the admin to allow the Desktop client.

---

## 8. Revoke access later

1. Open [https://myaccount.google.com/permissions](https://myaccount.google.com/permissions).
2. Remove **Email Cleanup Tool**.
3. Delete local `token.json` and `credentials.json` if you no longer need them.
