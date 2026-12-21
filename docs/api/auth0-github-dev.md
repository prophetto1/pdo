# GitHub sign-in in PDO Dev

PDO Dev uses a project-owned Auth0 tenant to connect GitHub sign-in. PDO's API handles the OAuth callback and creates the PDO browser session. The GitHub button is hidden by default, and email sign-in is available on the same page.

## Configure the two applications

1. In an [Auth0 Free tenant](https://auth0.com/signup), create a **Regular Web Application** named `PDO Dev`. Set **Allowed Callback URLs** to `http://127.0.0.1:8840/auth/oauth/auth0/callback`. On the application's Credentials tab select **Client Secret (Post)**, which matches the PDO API's token request. [Auth0 application settings](https://auth0.com/docs/get-started/applications/application-settings) · [Application authentication methods](https://support.auth0.com/center/s/article/authentication-method-configuration-limitations-for-auth0-applications)
2. In [GitHub OAuth Apps](https://github.com/settings/developers), register a Dev OAuth app with `http://127.0.0.1:8800/` as its homepage and `https://<your-auth0-tenant-domain>/login/callback` as its authorization callback URL.
3. In Auth0 under **Authentication → Social**, create the `github` connection for login. Enter the GitHub OAuth app credentials, select **Email address** and **Read user**, and enable the connection for `PDO Dev`. Use **Try Connection** to confirm your test identity's profile is returned. [Auth0 GitHub setup](https://auth0.com/docs/authenticate/identity-providers/social-identity-providers/github)

## Run PDO Dev

Supply these settings to the PDO API through your Dev environment. Store the Auth0 application credentials in the deployment's secret store. GitHub OAuth app credentials go into the Auth0 connection.

| Setting | Value |
| --- | --- |
| `PDO_AUTH0_DOMAIN` | The Auth0 tenant hostname, for example `your-tenant.us.auth0.com` |
| `PDO_AUTH0_CLIENT_ID` | The `PDO Dev` Auth0 application's client ID |
| `PDO_AUTH0_CLIENT_SECRET` | The `PDO Dev` Auth0 application's client secret |
| `PDO_PUBLIC_API_ORIGIN` | `http://127.0.0.1:8840` |
| `PDO_PUBLIC_WEB_ORIGIN` | `http://127.0.0.1:8800` |
| `PDO_OAUTH_GITHUB_ENABLED` | `true` |

Start the API with these settings and open [PDO Dev sign-in](http://127.0.0.1:8800/login). The **Continue with GitHub** button also appears on [sign-up](http://127.0.0.1:8800/signup). The button is hidden when provider discovery is unavailable or PDO is in single-owner mode.

1. Use a GitHub test identity with a verified email unique to the Dev instance. After consent, PDO should open Projects. Refresh the page to confirm the PDO session persists.
2. Sign out and repeat sign-in with the same GitHub identity to confirm it returns to the same PDO account.
3. Cancel GitHub sign-in to confirm PDO displays the cancellation and offers email sign-in again.

Before enabling social sign-in for public users, review PDO's existing verified-email matching rule against Auth0's guidance to authenticate both accounts before linking. [Auth0 guidance on verified email and account linking](https://auth0.com/docs/manage-users/user-accounts/user-profiles/verified-email-usage)
