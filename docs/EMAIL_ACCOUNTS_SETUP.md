# Email accounts: Gmail and Microsoft sign-in setup

My Agentic connects as many email accounts as you like: several Gmail accounts, several
Microsoft accounts (work Microsoft 365 and personal Outlook.com / Hotmail), and any other
mailbox over IMAP. IMAP works with no setup. Gmail and Microsoft sign-in each need one OAuth
app, created once by the owner. After that, every account of that kind connects with one click
from the Inbox (**Add another account**).

The same steps, with the redirect URIs already filled in for your address and fields to paste
the client ID and secret, are in the app under **Settings > Email accounts** (and in the Inbox's
Add account dialog when an app is missing).

Below, `https://YOUR-ADDRESS` is the app's public address, for example
`https://my.oriondesk.space`. The redirect URIs must match exactly (https, no trailing slash).
If the server runs behind a proxy, set `AGENTIC_PUBLIC_URL` to that address.

## Gmail (Google Cloud OAuth client)

1. Open the Google Cloud Console and create (or pick) a project.
   **APIs & Services > Library**: enable **Gmail API** and **Google Calendar API**.
2. **OAuth consent screen** (Google Auth Platform):
   - User type **External**. Fill in the app name, a support email and a developer email.
   - **Data access / Scopes**: add
     - `openid`
     - `.../auth/userinfo.email` (shown as "email")
     - `https://www.googleapis.com/auth/gmail.modify` (read, mark read, archive, trash)
     - `https://www.googleapis.com/auth/gmail.compose` (drafts and sending)
     - `https://www.googleapis.com/auth/calendar.events` (the calendar)
   - **Audience / Test users**: add every Gmail address you will connect.
   - Then **Publish app** (status *In production*). In *Testing* mode Google ends the sign-in
     after 7 days. An app Google has not verified shows "Google hasn't verified this app";
     choose **Advanced > Go to (app name)** to continue. That is expected for a personal app.
3. **Credentials > Create credentials > OAuth client ID**, type **Web application**:
   - Authorised JavaScript origin: `https://YOUR-ADDRESS`
   - Authorised redirect URI: `https://YOUR-ADDRESS/api/integrations/google/callback`
4. Copy the **Client ID** (ends with `.apps.googleusercontent.com`) and the **Client secret**
   into **Settings > Email accounts > Gmail** and save.
   (Alternatively set `AGENTIC_GOOGLE_CLIENT_ID` and `AGENTIC_GOOGLE_CLIENT_SECRET` on the
   server.)
5. Inbox > **Add another account > Gmail**: Google asks which account each time, so repeat for
   each Gmail address.

## Microsoft 365 and Outlook.com (Microsoft Entra app registration)

1. Microsoft Entra admin center (or Azure portal) > **App registrations > New registration**.
   A free personal Microsoft account can create one too.
2. **Supported account types**: *Accounts in any organizational directory (any Microsoft Entra
   ID tenant, multitenant) and personal Microsoft accounts (e.g. Skype, Xbox)*. This lets both
   work Microsoft 365 and personal Outlook.com / Hotmail / Live accounts sign in.
3. **Redirect URI**: platform **Web**, `https://YOUR-ADDRESS/api/integrations/microsoft/callback`
4. **API permissions > Add a permission > Microsoft Graph > Delegated permissions**:
   - `offline_access`, `openid`, `profile`, `email`, `User.Read`
   - `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`
   - for work accounts (Teams): `Chat.Read`, `ChatMessage.Send`, `Team.ReadBasic.All`,
     `Channel.ReadBasic.All`

   Each person consents for their own mailbox; no admin consent is needed for these.
   Personal Outlook.com accounts are asked for mail and calendar only (Microsoft does not offer
   Teams scopes to personal accounts).
5. **Certificates & secrets > New client secret**: copy its **Value** (not the Secret ID).
   From **Overview**, copy the **Application (client) ID**.
6. Paste both into **Settings > Email accounts > Microsoft** and save. The app saves the tenant
   as `common` (work and personal accounts).
   (Alternatively set `AGENTIC_MS_CLIENT_ID`, `AGENTIC_MS_CLIENT_SECRET` and
   `AGENTIC_MS_TENANT=common` on the server.)
7. Inbox > **Add another account**: choose **Microsoft 365 (work or school)** for a work
   account or **Outlook.com or Hotmail (personal)** for a personal one. Microsoft shows its
   account picker each time, so repeat for each account.

## Using several accounts

- Each account shows in the Inbox's account list by its address (or the name you give it with
  **Name this account**). **Send from this account by default** picks where new mail goes out
  from. **Remove from the inbox** disconnects only that account.
- Connecting the same address again just reconnects it; it never appears twice.
- The AI (web chat, tasks, and the owner's own WhatsApp) can use every account: "check all my
  inboxes", "which account got the invoice from X?", "draft replies to the unread emails in my
  Outlook", "reply to that from my work Gmail", "send this from me@example.com",
  "call fitri@example.com 'Work' and send from it by default". Replies go out from the account
  the email is in unless you name another. Sending asks for your approval unless you change
  that on the agent's page.
- Only the owner's own conversations and tasks may use the mailboxes. Other people (another
  member, or a guest on the owner's WhatsApp number) never can.
