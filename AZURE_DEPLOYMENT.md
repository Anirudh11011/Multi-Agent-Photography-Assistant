# Deploying ShutterAide on Azure App Service

GitHub stores the code. Azure pulls the `azure-deployment` branch, installs the packages
and runs the app. Everything is done in the Azure portal: no Docker, no Azure CLI.

The portal changes from time to time, so a label may differ slightly from what is written here.

## Before you start

You need:

- An Azure account with a subscription
- The code on GitHub, in the `azure-deployment` branch
- A Groq API key
- A Postgres connection string (e.g. from Neon). Without one the app still works, but
  transcripts can be lost when it restarts or redeploys
- Optional: a LangSmith API key

Never commit `.env` or paste real keys into this file.

## 1. Check the code

These must be in the root of the branch:

| File | Why |
|---|---|
| `streamlit_app.py` | The app's entry point |
| `requirements.txt` | The only package list Azure reads. Its last line must be `-c constraints.txt` |
| `constraints.txt` | The exact package versions known to work |
| `.streamlit/config.toml` | Theme, and serving of the background image |

Push the branch:

```bash
git checkout azure-deployment
git push -u origin azure-deployment
```

## 2. Create the web app

In the [Azure portal](https://portal.azure.com): **App Services → Create → Web App**.

| Field | Value |
|---|---|
| Resource group | Create new: `shutteraide-rg` |
| Name | Anything unique; it becomes part of the web address |
| Publish (if shown) | Code |
| Runtime stack | Python 3.14 |
| Operating system (if shown) | Linux |
| Region | One near you |
| Pricing plan | Basic B1 |

Free F1 also exists, but it allows only 60 CPU minutes a day and 1 GB of memory, and it
has no Always On.

Select **Review + create → Create → Go to resource**.

## 3. Add the keys

**Settings → Environment variables → App settings → Add**:

| Name | Value |
|---|---|
| `GROQ_API_KEY` | Your Groq key |
| `TAVILY_API_KEY` | Your Tavily key (web search). Without it, web search is off |
| `DATABASE_URL` | Your Postgres connection string |
| `APP_ENV` | `deploy` |
| `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true` |
| `LANGSMITH_API_KEY` | Optional |

Select **Apply**, then **Apply** again on the main page.

## 4. Set the startup command

**Settings → Configuration**. The **Startup command** box is under **Stack settings** or
**General settings**, depending on the portal version:

```
python -m streamlit run streamlit_app.py --server.port 8000 --server.address 0.0.0.0 --server.headless true --server.runOnSave false
```

On the same page, set:

- **Always On:** On (not available on F1). Otherwise the app unloads when idle and open chats are lost
- **SCM Basic Auth Publishing:** On. Azure needs it to be notified of pushes to GitHub
- **Web sockets:** On, if the option is shown

Save.

**If the startup command box is missing**, open Cloud Shell (the `>_` icon in the top bar),
choose Bash, and run this with your app's name (on F1, use `--always-on false`):

```bash
az webapp config set -g shutteraide-rg -n YOUR-APP-NAME \
  --web-sockets-enabled true --always-on true \
  --startup-file "python -m streamlit run streamlit_app.py --server.port 8000 --server.address 0.0.0.0 --server.headless true --server.runOnSave false"
```

## 5. Connect GitHub

**Deployment Center → Settings**:

1. Set **Source** to **GitHub** and sign in.
2. Select **Change provider → App Service Build Service → OK**. The default, GitHub Actions,
   builds on GitHub instead of Azure.
3. Choose the organization, the repository and the `azure-deployment` branch.
4. Select **Save**. The first deployment starts.

## 6. Wait for the build

Watch **Deployment Center → Logs**.

- A `temp-...` row marked **Pending** is a placeholder while Azure fetches the code. Ignore it.
- Watch the row showing your latest commit ID until it says **Success**.
- Don't push, restart or change settings while it is building.

## 7. Check the app

Open the **Default domain** link on the **Overview** page. The first load can be slow. Then:

- [ ] Ask a camera settings question
- [ ] Attach a file and ask about it
- [ ] Upload a photo and ask for an edit

## 8. Set a budget alert

**Cost Management → Budgets → Add**. B1 is charged around the clock, even while the app is stopped.

## Releasing an update

```bash
git checkout azure-deployment
git push
```

Every push to this branch redeploys and restarts the app, which clears open chats.

After adding a package to `requirements.txt`, add its tested version to `constraints.txt` too.

## If something goes wrong

| Problem | Check |
|---|---|
| Build says **Failed** | Select the commit ID in **Deployment Center → Logs** and read the last lines |
| "Application Error" after a successful build | The startup command (step 4), then **Log stream** |
| Page is blank or stuck on "Connecting" | Web sockets are on (step 4) |
| App says the Groq key is missing | `GROQ_API_KEY` in step 3, and that you selected **Apply** twice |
| Pushes don't trigger a deployment | **SCM Basic Auth Publishing** is on, and the right branch is connected |
| Wrong package versions installed | `-c constraints.txt` is the last line of `requirements.txt` |

## Good to know

- **Run one instance only.** Chats are in memory and edited photos are on the local disk, so
  a second instance would not have them.
- **The guide archive is not deployed.** `chroma_langchain_db/` is git-ignored, so the app
  starts with an empty archive and relies on attached files and web search.

## Deleting everything

In **Resource groups**, open `shutteraide-rg` and select **Delete resource group**. This
permanently removes the app and its plan, and stops their charges. A database hosted
elsewhere is not affected.
