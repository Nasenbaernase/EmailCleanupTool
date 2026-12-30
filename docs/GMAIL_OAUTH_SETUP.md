# Gmail Google sign-in setup (beginner guide)

This guide walks through creating a **Desktop** OAuth client so Email Cleanup Tool can sign in with Google and then talk to Gmail over **IMAP** (`imap.gmail.com`) using SASL XOAUTH2 — the same approach Outlook and Thunderbird use.

You do **not** need this guide for Demo Mode or password / App Password IMAP.

Google’s Cloud Console labels change from time to time. Where the new **Google Auth Platform** names differ from the older **APIs & Services** names, both are listed.

---

## What you will create

| File | Purpose | Keep private? |
| --- | --- | --- |
| `credentials.json` | Desktop OAuth client ID + secret. Identifies *this app* to Google. | Yes |
| `token-imap.json` | Created after you sign in. Lets the app refresh IMAP access without asking every time. | Yes |

Neither file belongs in git, email, or a shared zip. This project’s `.gitignore` already excludes them.

A leftover `token.json` from the retired Gmail API connection is **not** reused. That file only granted `gmail.modify`. IMAP needs `https://mail.google.com/`, so the app asks you to sign in again and writes `token-imap.json`.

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

## 2. Does the Gmail API need to be enabled?

**The app does not call the Gmail REST API.** After Google sign-in it connects to `imap.gmail.com` with IMAP and XOAUTH2. Listing, reading, Trash, and permanent delete all go over IMAP.

Google’s IMAP XOAUTH2 documentation requires the OAuth scope `https://mail.google.com/`. It does not say that `gmail.googleapis.com` must be enabled for the IMAP protocol itself.

In Cloud Console, Gmail scopes often do not appear on the **Data Access** page until the Gmail API is enabled for that project. If you cannot add `https://mail.google.com/`:

1. Open [https://console.cloud.google.com/apis/library/gmail.googleapis.com](https://console.cloud.google.com/apis/library/gmail.googleapis.com)
2. Click **Enable**
3. Return to **Google Auth Platform → Data Access** and add `https://mail.google.com/`

Enabling the API only unlocks the consent-screen scope. Email Cleanup Tool still uses IMAP, not REST.

The app learns your Gmail address from OpenID Connect (`openid` + email), not from `users.getProfile`.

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

The setup wizard itself does **not** include a Test users step. Finish the wizard first, then add yourself as described in section 4.

### 3d. Scopes

The app requests these scopes at sign-in time. You may also add them under **Data Access** / **Scopes**:

| Scope | Why the app asks |
| --- | --- |
| `https://mail.google.com/` | Required for Gmail IMAP. Google’s consent text is **“Read, compose, send, and permanently delete all your email from Gmail.”** The app never sends mail. |
| `openid` | Lets Google return an ID token after sign-in. |
| `https://www.googleapis.com/auth/userinfo.email` | Lets the app read your Gmail address for XOAUTH2. |

Because the IMAP scope already allows permanent delete, choosing **Permanently Delete** does not open a second consent screen. The two confirmation dialogs still appear, and **Move to Trash** remains the default.

### 3e. Contact email

1. Enter your Gmail address as the developer contact.
2. Finish the wizard (**Save and continue** / **Back to dashboard**).

---

## 4. Add yourself as a Test user

This step is required in Testing mode. Do it **after** the consent-screen wizard is finished.

1. Open [https://console.developers.google.com/auth/audience](https://console.developers.google.com/auth/audience)  
   (Google Auth Platform → **Audience** → **Test users**).
2. Click **Add users**.
3. Type the Gmail address you will clean, for example `you@gmail.com`.
4. Click **Save**.

If this address is missing, Google shows **Access blocked: This app’s request is invalid** or **Access blocked: email-cleanup-tool has not completed the Google verification process**. Add the address as a Test user and try again.

---

## 5. Create a Desktop OAuth client and download `credentials.json`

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

## 6. IMAP access and folder size limits

Personal Gmail accounts have had IMAP **always on** since January 2025. There is no **Enable IMAP** option, and you do not need to turn anything on. See [Add Gmail to another email client](https://support.google.com/mail/answer/7126229).

If this is a **Google Workspace** account, an administrator can still disable IMAP. Ask the admin to allow IMAP for the account.

For a very large mailbox, still check folder size limits:

1. In Gmail on the web, click the gear → **See all settings**.
2. Open **Forwarding and POP/IMAP**.
3. Under **Folder size limits**, choose **Do not limit the number of messages in an IMAP folder**.  
   If this is left at 1,000 or another cap, a 500,000-message Inbox looks small to every IMAP client, including this app.
4. Save changes.

---

## 7. Install the optional Python packages

From the unzipped project folder:

```bash
pip install -r requirements-oauth.txt
```

That installs:

- `google-auth`
- `google-auth-oauthlib`
- `google-auth-httplib2`

Demo Mode and password IMAP do not need these packages.

---

## 8. Sign in from the desktop app

1. Start the app: `python -m email_cleanup_tool`
2. Click **Connect / Account**.
3. Mode: **Gmail (Google sign-in)**.
4. Click **Browse…** and select your `credentials.json`.
5. Choose **Spam** or **Inbox**.
6. Click **Connect**.
7. A browser window opens on Google’s consent screen.
8. Pick the Gmail account you added as a Test user.
9. If Google shows **Google hasn’t verified this app**, click **Continue** (this is expected in Testing mode for your own project).
10. Review the requested permission (**Read, compose, send, and permanently delete all your email from Gmail**) and click **Allow**. The app never sends mail.
11. The browser shows a success page. Return to the desktop app.

The app writes `token-imap.json` next to `credentials.json`. Later launches reuse that token until it expires or you delete it. Access tokens last about an hour; the app refreshes them and reconnects IMAP if Gmail closes the session.

If you previously used the Gmail API connection, ignore the old `token.json` and complete this sign-in once.

---

## 9. Common gotchas

### Access blocked / app not verified

- Confirm the Gmail address is listed under **Test users** at [https://console.developers.google.com/auth/audience](https://console.developers.google.com/auth/audience).
- Confirm you signed into the browser with that same address.
- Confirm the Cloud project is the one where you created the Desktop client.

### “invalid_client” or “unauthorized_client”

- The JSON must be a **Desktop app** client, not a Web client.
- Download the JSON again if the file was edited or truncated.

### IMAP folder looks incomplete

- Set Gmail **Folder size limits** to **Do not limit the number of messages in an IMAP folder**.
- Personal Gmail accounts have IMAP always on. For Workspace accounts, ask the admin whether IMAP is allowed.

### Tokens expire after 7 days

While the consent screen stays in **Testing**, Google expires refresh tokens after about **7 days**. When that happens, Connect again. The app opens the browser for a fresh sign-in instead of failing on the expired token. You can also delete `token-imap.json` first if you want a clean start.

That weekly re-login is normal for a personal Testing project. You do not need to publish the app to keep using it yourself.

### Browser does not open

- Allow the app to open your default browser.
- Temporarily disable a strict firewall that blocks `localhost` redirects.
- Run the app from a normal user account (not a locked-down remote session without a browser).

### Workspace / school accounts

An administrator may block IMAP or restricted scopes. Use a personal Gmail account, or ask the admin to allow the Desktop client and IMAP.

---

## 10. Revoke access later

1. Open [https://myaccount.google.com/permissions](https://myaccount.google.com/permissions).
2. Remove **Email Cleanup Tool**.
3. Delete local `token-imap.json`, leftover `token.json`, and `credentials.json` if you no longer need them.
