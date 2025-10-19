# Furniture Cost App — Streamlit

This repo contains a Streamlit app ready to deploy on **Streamlit Community Cloud**.

## Deploy steps (quick)

1. Create a new GitHub repo (public or private).
2. Upload these files to the repo:  
   - `streamlit_app.py`  
   - `requirements.txt`
3. Go to https://share.streamlit.io (Streamlit Community Cloud) → **New app**.
4. Connect your GitHub account, select the repo, branch, and set **Main file path** to `streamlit_app.py`.
5. Click **Deploy**.

### Database (MySQL) note
The app can connect to MySQL using SQLAlchemy + PyMySQL. On Streamlit Cloud, ensure your database is reachable from the public internet (allowlist Streamlit’s egress IPs if needed). The app asks for host/user/password/db in the UI.

(Optional) If you want to store credentials in Streamlit **Secrets** and auto-fill the UI, add keys in the app or modify the code to read `st.secrets`:

```python
# Example snippet you can add near the top of streamlit_app.py
db_defaults = dict(st.secrets.get("db", {}))
host = st.text_input("Host", db_defaults.get("host",""))
user = st.text_input("User", db_defaults.get("user",""))
pw   = st.text_input("Password", db_defaults.get("password",""), type="password")
name = st.text_input("Database", db_defaults.get("name",""))
```

Then, set **Secrets** in the app’s **Settings → Secrets**:

```toml
[db]
host = "your-db-host"
user = "your-user"
password = "your-password"
name = "your-db-name"
```