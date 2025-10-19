import os, json, re, secrets, string, sys, subprocess, smtplib, ssl
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

import streamlit as st
import pandas as pd

# ---------- Self-healing dependencies ----------
NEEDED = ["sqlalchemy", "pymysql", "reportlab", "passlib", "openpyxl", "bcrypt", "toml", "pyyaml"]
_missing = []
for pkg in NEEDED:
    try:
        __import__(pkg if pkg != "passlib" else "passlib.hash")
    except Exception:
        _missing.append(pkg)

if _missing:
    try:
        with st.spinner("Instaluję brakujące pakiety: " + ", ".join(_missing)):
            subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", "pip", "wheel", "setuptools"])
            subprocess.check_call([sys.executable, "-m", "pip", "install", *(_missing)])
    except Exception as e:
        st.warning(f"Nie udało się automatycznie doinstalować: {_missing} ({e}).")

# Imports after installs
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
try:
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    REPORTLAB_OK = True
except Exception:
    REPORTLAB_OK = False

# Password hashing
from passlib.hash import pbkdf2_sha256
HAS_BCRYPT = False
try:
    from passlib.hash import bcrypt as _bcrypt
    try:
        _ = _bcrypt.hash("x")
        HAS_BCRYPT = True
    except Exception:
        HAS_BCRYPT = False
except Exception:
    HAS_BCRYPT = False

def hash_password(pw: str) -> str:
    if HAS_BCRYPT: return _bcrypt.hash(pw)
    return pbkdf2_sha256.hash(pw)

def verify_password(pw: str, hashed: str) -> bool:
    try:
        if hashed.startswith("$2") and HAS_BCRYPT and _bcrypt.verify(pw, hashed): return True
        if hashed.startswith("$pbkdf2-sha256$") and pbkdf2_sha256.verify(pw, hashed): return True
    except Exception: pass
    try: return pbkdf2_sha256.verify(pw, hashed)
    except Exception: return False

st.set_page_config(page_title="FurnitureCost v4.8.1", page_icon="🪚", layout="wide")

APP_SUPPORT_DIR = os.path.expanduser("~/Library/Application Support/FurnitureCostApp")
os.makedirs(APP_SUPPORT_DIR, exist_ok=True)
CFG_PATH = os.path.join(APP_SUPPORT_DIR, "config_v4_8_0.json")

DEFAULT_CFG = {
    "db": {"host":"", "port":3306, "name":"", "user":"", "password":""},
    "app": {"base_url":"http://localhost:8512", "allow_signup": True},
    "smtp":{"host":"", "port":587, "username":"", "password":"", "sender":""}
}

def read_cfg():
    if not os.path.exists(CFG_PATH):
        with open(CFG_PATH, "w", encoding="utf-8") as f: json.dump(DEFAULT_CFG, f, indent=2, ensure_ascii=False)
        return DEFAULT_CFG.copy()
    try:
        current = json.loads(Path(CFG_PATH).read_text(encoding="utf-8"))
        # ensure keys
        for k in DEFAULT_CFG:
            if k not in current: current[k] = DEFAULT_CFG[k]
        for k in DEFAULT_CFG["smtp"]:
            if k not in current.get("smtp", {}): current["smtp"][k] = DEFAULT_CFG["smtp"][k]
        return current
    except Exception:
        return DEFAULT_CFG.copy()

def write_cfg(cfg):
    Path(CFG_PATH).write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")

cfg = read_cfg()

# ---------- DB schema ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  full_name VARCHAR(255) NULL,
  is_admin TINYINT(1) NOT NULL DEFAULT 0,
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  is_verified TINYINT(1) NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tokens (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  purpose ENUM('reset','activation') NOT NULL DEFAULT 'reset',
  code VARCHAR(16) NOT NULL,
  expires_at DATETIME NOT NULL,
  used TINYINT(1) NOT NULL DEFAULT 0,
  CONSTRAINT fk_tok_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  INDEX idx_tok_user (user_id),
  INDEX idx_tok_code (code, purpose)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS user_defaults (
  user_id BIGINT PRIMARY KEY,
  vat_pct DECIMAL(6,2) NOT NULL DEFAULT 23.00,
  markup_pct DECIMAL(6,2) NOT NULL DEFAULT 120.00,
  price_mode ENUM('Brutto','Netto') NOT NULL DEFAULT 'Brutto',
  waste_pct_default DECIMAL(6,2) NOT NULL DEFAULT 0.00,
  CONSTRAINT fk_ud_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS groups (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT NULL,
  name VARCHAR(128) NOT NULL,
  UNIQUE KEY uniq_g (user_id, name),
  CONSTRAINT fk_g_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS subcategories (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT NULL,
  group_id BIGINT NOT NULL,
  name VARCHAR(128) NOT NULL,
  UNIQUE KEY uniq_s (user_id, group_id, name),
  CONSTRAINT fk_s_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_s_group FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS materials (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT NULL,
  group_id BIGINT NOT NULL,
  subcat_id BIGINT NOT NULL,
  name VARCHAR(255) NOT NULL,
  unit VARCHAR(16) NOT NULL,
  price DECIMAL(12,2) NOT NULL DEFAULT 0,
  price_type ENUM('Brutto','Netto') NOT NULL DEFAULT 'Brutto',
  notes VARCHAR(512) NULL,
  UNIQUE KEY uniq_m (user_id, group_id, subcat_id, name),
  CONSTRAINT fk_m_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_m_group FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
  CONSTRAINT fk_m_sub FOREIGN KEY (subcat_id) REFERENCES subcategories(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS quotes (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  name VARCHAR(255) NOT NULL,
  room VARCHAR(255) NULL,
  description VARCHAR(500) NULL,
  qdate DATE NOT NULL,
  vat_pct DECIMAL(6,2) NOT NULL,
  markup_pct DECIMAL(6,2) NOT NULL,
  price_mode ENUM('Brutto','Netto') NOT NULL,
  client_name VARCHAR(255) NULL,
  client_email VARCHAR(255) NULL,
  client_phone VARCHAR(64) NULL,
  client_addr1 VARCHAR(255) NULL,
  client_addr2 VARCHAR(255) NULL,
  client_city VARCHAR(128) NULL,
  client_postcode VARCHAR(32) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_q_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  INDEX idx_q_user (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS quote_items (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  quote_id BIGINT NOT NULL,
  group_name VARCHAR(128) NOT NULL,
  subcategory_name VARCHAR(128) NOT NULL,
  item_name VARCHAR(255) NOT NULL,
  unit VARCHAR(16) NOT NULL,
  qty DECIMAL(12,3) NOT NULL,
  waste_pct DECIMAL(6,2) NOT NULL,
  unit_price DECIMAL(12,2) NOT NULL,
  is_gross TINYINT(1) NOT NULL,
  CONSTRAINT fk_qi_quote FOREIGN KEY (quote_id) REFERENCES quotes(id) ON DELETE CASCADE,
  INDEX idx_qi_quote (quote_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS quote_files (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  quote_id BIGINT NOT NULL,
  filename VARCHAR(255) NOT NULL,
  mime VARCHAR(64) NOT NULL,
  data LONGBLOB NOT NULL,
  uploaded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_qf_quote FOREIGN KEY (quote_id) REFERENCES quotes(id) ON DELETE CASCADE,
  INDEX idx_qf_quote (quote_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO groups (user_id, name) VALUES
 (NULL,'Baza'),(NULL,'Okucia'),(NULL,'Inne akcesoria');
INSERT IGNORE INTO subcategories (user_id, group_id, name)
SELECT NULL, g.id, s.name FROM
 (SELECT 'Baza' gname UNION ALL SELECT 'Okucia' UNION ALL SELECT 'Inne akcesoria') gn
JOIN groups g ON g.user_id IS NULL AND g.name=gn.gname
JOIN (SELECT 'Płyty' name UNION ALL SELECT 'Blaty' UNION ALL SELECT 'Fronty' UNION ALL SELECT 'Splashe' UNION ALL SELECT 'HDF'
      UNION ALL SELECT 'Szuflady' UNION ALL SELECT 'Szuflady wewnętrzne' UNION ALL SELECT 'Zawiasy' UNION ALL SELECT 'Podnośniki' UNION ALL SELECT 'Tip-ony' UNION ALL SELECT 'Uchwyty'
      UNION ALL SELECT 'Nóżki' UNION ALL SELECT 'Silikony' UNION ALL SELECT 'Wkręty' UNION ALL SELECT 'Carga' UNION ALL SELECT 'Nerki' UNION ALL SELECT 'Oświetlenie LED') s;
"""

def mysql_url_from_cfg(c):
    db = c["db"]
    host = db.get("host","").strip()
    user = db.get("user","").strip()
    pw = db.get("password","")
    name = db.get("name","").strip()
    port = int(db.get("port",3306))
    if not (host and user and name): return None
    return f"mysql+pymysql://{user}:{pw}@{host}:{port}/{name}?charset=utf8mb4"

@st.cache_resource(show_spinner=False)
def get_engine(url: str):
    return create_engine(url, pool_pre_ping=True, future=True)

def try_connect(engine):
    try:
        with engine.begin() as c: c.execute(text("SELECT 1"))
        return True, ""
    except Exception as e:
        return False, str(e)

def run_schema(engine):
    with engine.begin() as conn:
        for stmt in [s.strip() for s in SCHEMA.strip().split(";\n") if s.strip()]:
            try: conn.execute(text(stmt))
            except Exception as e:
                if "Duplicate" in str(e) or "already exists" in str(e): pass
                else: raise
        alters = [
            ("quotes","client_name","ALTER TABLE quotes ADD COLUMN client_name VARCHAR(255) NULL"),
            ("quotes","client_email","ALTER TABLE quotes ADD COLUMN client_email VARCHAR(255) NULL"),
            ("quotes","client_phone","ALTER TABLE quotes ADD COLUMN client_phone VARCHAR(64) NULL"),
            ("quotes","client_addr1","ALTER TABLE quotes ADD COLUMN client_addr1 VARCHAR(255) NULL"),
            ("quotes","client_addr2","ALTER TABLE quotes ADD COLUMN client_addr2 VARCHAR(255) NULL"),
            ("quotes","client_city","ALTER TABLE quotes ADD COLUMN client_city VARCHAR(128) NULL"),
            ("quotes","client_postcode","ALTER TABLE quotes ADD COLUMN client_postcode VARCHAR(32) NULL")
        ]
        for tbl, col, sql in alters:
            try:
                conn.execute(text(f"SELECT {col} FROM {tbl} LIMIT 1"))
            except Exception:
                try: conn.execute(text(sql))
                except Exception: pass

# ---------- Users & tokens & auth ----------
from sqlalchemy import text as _t
def issue_token(engine, user_id, purpose="reset", minutes=60):
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    exp = datetime.utcnow() + timedelta(minutes=minutes)
    with engine.begin() as c:
        c.execute(_t("""INSERT INTO tokens(user_id, purpose, code, expires_at) VALUES (:u,:p,:c,:e)"""),
                  {"u":user_id,"p":purpose,"c":code,"e":exp})
    return code, exp

def consume_token(engine, email, purpose, code):
    with engine.begin() as c:
        row = c.execute(_t("""SELECT t.id, t.user_id, t.expires_at, t.used FROM tokens t
                              JOIN users u ON u.id=t.user_id
                              WHERE u.email=:e AND t.purpose=:p AND t.code=:c
                              ORDER BY t.id DESC LIMIT 1"""),
                        {"e": email.lower(), "p": purpose, "c": code}).mappings().first()
        if not row: return None, "Kod nieprawidłowy."
        if row["used"]: return None, "Kod został już użyty."
        if datetime.utcnow() > row["expires_at"]: return None, "Kod wygasł."
        c.execute(_t("UPDATE tokens SET used=1 WHERE id=:id"), {"id": row["id"]})
        return row["user_id"], ""

def create_user(engine, email, password, full_name="", is_admin=False, active=True, verified=True):
    pw_hash = hash_password(password)
    with engine.begin() as c:
        uid = c.execute(_t("""INSERT INTO users(email, password_hash, full_name, is_admin, is_active, is_verified)
                              VALUES (:e,:p,:n,:a,:ac,:v)"""),
                        {"e": email.lower(), "p": pw_hash, "n": full_name,
                         "a": 1 if is_admin else 0, "ac": 1 if active else 0, "v": 1 if verified else 0}).lastrowid
        c.execute(_t("""INSERT INTO user_defaults(user_id) VALUES (:u)"""), {"u": uid})
    return uid

def find_user(engine, email):
    with engine.begin() as c:
        row = c.execute(_t("""SELECT id, email, password_hash, full_name, is_admin, is_active, is_verified
                              FROM users WHERE email=:e"""), {"e": email.lower()}).mappings().first()
        return dict(row) if row else None

def list_users(engine):
    with engine.begin() as c:
        rows = c.execute(_t("""SELECT id, email, full_name, is_admin, is_active, is_verified, created_at
                               FROM users ORDER BY id DESC""")).mappings().all()
        return [dict(r) for r in rows]

def set_user_flags(engine, user_id, is_admin=None, is_active=None, is_verified=None):
    with engine.begin() as c:
        sets, params = [], {"id": user_id}
        if is_admin is not None: sets.append("is_admin=:a"); params["a"]=1 if is_admin else 0
        if is_active is not None: sets.append("is_active=:ac"); params["ac"]=1 if is_active else 0
        if is_verified is not None: sets.append("is_verified=:v"); params["v"]=1 if is_verified else 0
        if not sets: return
        c.execute(_t("UPDATE users SET " + ",".join(sets) + " WHERE id=:id"), params)

def delete_user(engine, user_id):
    with engine.begin() as c:
        c.execute(_t("DELETE FROM users WHERE id=:id"), {"id": user_id})

def auth_login(engine, email, password):
    u = find_user(engine, email)
    if not u: return None, "Nie ma takiego użytkownika."
    if not u["is_active"]: return None, "Konto oczekuje na aktywację przez administratora."
    if not u["is_verified"]: return None, "Konto niezweryfikowane."
    if not verify_password(password, u["password_hash"]): return None, "Błędne hasło."
    return u, ""

# ---------- User defaults ----------
def get_user_defaults(engine, user_id):
    with engine.begin() as c:
        row = c.execute(text("""SELECT vat_pct, markup_pct, price_mode, waste_pct_default
                                FROM user_defaults WHERE user_id=:u"""), {"u": user_id}).mappings().first()
        if not row:
            c.execute(text("INSERT INTO user_defaults(user_id) VALUES (:u)"), {"u": user_id})
            return {"vat_pct":23.0, "markup_pct":120.0, "price_mode":"Brutto", "waste_pct_default":0.0}
        return dict(row)

def set_user_defaults(engine, user_id, vat, markup, mode, waste=0.0):
    with engine.begin() as c:
        c.execute(text("""INSERT INTO user_defaults(user_id, vat_pct, markup_pct, price_mode, waste_pct_default)
                          VALUES (:u,:v,:m,:pm,:w)
                          ON DUPLICATE KEY UPDATE vat_pct=:v, markup_pct=:m, price_mode=:pm, waste_pct_default=:w"""),
                  {"u":user_id,"v":vat,"m":markup,"pm":mode,"w":waste})

# ---------- Utility ----------
def parse_db_settings_from_obj(obj: dict) -> dict:
    if not isinstance(obj, dict): return {}
    if "db" in obj and isinstance(obj["db"], dict): src = obj["db"]
    else: src = obj
    keymap = {
        "host": ["host","db_host","mysql_host","DB_HOST","MYSQL_HOST"],
        "port": ["port","db_port","mysql_port","DB_PORT","MYSQL_PORT"],
        "name": ["name","database","schema","DB_NAME","MYSQL_DATABASE","MYSQL_DB","DB_SCHEMA"],
        "user": ["user","username","db_user","DB_USER","MYSQL_USER","MYSQL_USERNAME"],
        "password": ["password","pass","db_password","DB_PASSWORD","MYSQL_PASSWORD"]
    }
    out = {}
    for k, aliases in keymap.items():
        for a in aliases:
            if a in src: out[k] = src[a]; break
    if "port" in out:
        try: out["port"] = int(str(out["port"]).strip())
        except: out["port"] = 3306
    return out

def parse_db_file(uploaded_file) -> dict:
    name = uploaded_file.name.lower()
    data = uploaded_file.read()
    try:
        if name.endswith(".json"):
            obj = json.loads(data.decode("utf-8")); return parse_db_settings_from_obj(obj)
        if name.endswith(".toml"):
            import toml; obj = toml.loads(data.decode("utf-8")); return parse_db_settings_from_obj(obj)
        if name.endswith(".yaml") or name.endswith(".yml"):
            import yaml; obj = yaml.safe_load(data.decode("utf-8")); return parse_db_settings_from_obj(obj)
        if name.endswith(".env"):
            env = {}
            for line in data.decode("utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"): continue
                if "=" in line:
                    k,v = line.split("=",1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
            return parse_db_settings_from_obj(env)
    except Exception as e:
        st.error(f"Nie udało się odczytać pliku: {e}")
    return {}

def _push_vals_to_session(scope: str, vals: dict):
    mapping = { "host": f"{scope}_db_host", "port": f"{scope}_db_port", "name": f"{scope}_db_name", "user": f"{scope}_db_user", "password": f"{scope}_db_password" }
    for k, sk in mapping.items():
        if k in vals: st.session_state[sk] = vals[k]

def render_db_import_export(scope="login"):
    st.markdown("##### 📄 Import/Eksport ustawień DB")
    up = st.file_uploader("Plik ustawień (.json / .toml / .yaml / .yml / .env)", type=["json","toml","yaml","yml","env"], key=f"{scope}_db_upl")
    col1,col2 = st.columns(2)
    if col1.button("📥 Wczytaj z pliku (tymczasowo)", key=f"{scope}_db_import_btn"):
        if not up: st.warning("Najpierw wybierz plik.")
        else:
            vals = parse_db_file(up)
            if not vals: st.error("Nie znaleziono danych połączenia w pliku.")
            else:
                for k in ("host","port","name","user","password"):
                    if k in vals: cfg["db"][k] = vals[k]
                _push_vals_to_session(scope, vals)
                st.success("Załadowano ustawienia (tymczasowo)."); st.rerun()
    export_json = json.dumps(cfg["db"], indent=2, ensure_ascii=False)
    col2.download_button("📤 Eksportuj aktualne do JSON", data=export_json, file_name="db_settings.json", mime="application/json", key=f"{scope}_db_export_btn")
    with st.expander("Jakie klucze są wspierane?"):
        st.caption("Plik może mieć strukturę: `{\"db\":{\"host\",\"port\",\"name\",\"user\",\"password\"}}` **albo** płaskie klucze środowiskowe: `DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD`.")

# ---------- Start ----------
def onboarding_or_connect():
    url = mysql_url_from_cfg(cfg)
    if not url:
        st.info("Skonfiguruj **zdalną bazę MySQL** i uruchom instalację struktury. Możesz też **wczytać ustawienia z pliku** poniżej.")
        render_db_settings(scope="login"); st.stop()
    eng = get_engine(url)
    ok, msg = try_connect(eng)
    if not ok:
        st.error(f"Brak połączenia z DB: {msg}")
        render_db_settings(scope="login"); st.stop()
    try: run_schema(eng)
    except Exception as e:
        st.error(f"Nie udało się przygotować struktury bazy: {e}"); st.stop()
    st.session_state["engine"] = eng

def render_db_settings(scope="login"):
    st.subheader("🔧 Konfiguracja zdalnej bazy MySQL")
    db = cfg["db"]
    render_db_import_export(scope=scope)
    db["host"] = st.text_input("Host", value=db.get("host",""), key=f"{scope}_db_host")
    db["port"] = st.number_input("Port", min_value=1, max_value=65535, value=int(db.get("port",3306)), key=f"{scope}_db_port")
    db["name"] = st.text_input("Nazwa bazy (schema)", value=db.get("name",""), key=f"{scope}_db_name")
    db["user"] = st.text_input("Użytkownik DB", value=db.get("user",""), key=f"{scope}_db_user")
    db["password"] = st.text_input("Hasło DB", value=db.get("password",""), type="password", key=f"{scope}_db_password")
    c1,c2,c3 = st.columns(3)
    if c1.button("💾 Zapisz ustawienia DB (trwale)", key=f"{scope}_db_save"): write_cfg(cfg); st.success("Zapisano do pliku konfiguracyjnego.")
    url = mysql_url_from_cfg(cfg)
    if c2.button("🔗 Test połączenia", key=f"{scope}_db_test"):
        if not url: st.error("Uzupełnij dane połączenia.")
        else:
            ok, msg = try_connect(get_engine(url)); st.success("OK.") if ok else st.error(f"Błąd: {msg}")
    if c3.button("🧱 Zainstaluj/aktualizuj strukturę bazy", key=f"{scope}_db_ddl"):
        if not url: st.error("Najpierw uzupełnij i zapisz połączenie (lub wczytaj tymczasowo).")
        else:
            try: eng = get_engine(url); run_schema(eng); st.success("Struktura gotowa.")
            except Exception as e: st.error(f"DDL błąd: {e}")

onboarding_or_connect()

# Bootstrap admin (first user)
def admin_bootstrap_screen():
    st.title("👑 Konfiguracja administratora (pierwsze uruchomienie)")
    st.info("W bazie nie ma żadnych użytkowników. Utwórz pierwsze **konto administratora**.")
    em = st.text_input("E-mail administratora", key="boot_email")
    nm = st.text_input("Imię i nazwisko / nazwa", key="boot_name")
    p1 = st.text_input("Hasło", type="password", key="boot_p1")
    p2 = st.text_input("Powtórz hasło", type="password", key="boot_p2")
    if st.button("Utwórz konto administratora", key="boot_create"):
        if not re.match(r"[^@]+@[^@]+\.[^@]+", em or ""): st.error("Podaj prawidłowy e-mail."); return
        if not p1 or p1 != p2: st.error("Hasła nie pasują."); return
        try:
            uid = create_user(st.session_state["engine"], em, p1, full_name=nm, is_admin=True, active=True, verified=True)
            st.success("Konto administratora utworzone. Możesz się zalogować.")
            st.session_state["bootstrap_done"] = True; st.rerun()
        except Exception as e: st.error(f"Nie udało się utworzyć konta admina: {e}")

def user_count(engine):
    with engine.begin() as c:
        cnt = c.execute(text("SELECT COUNT(*) FROM users")).scalar()
        return int(cnt or 0)

try:
    total_users = user_count(st.session_state["engine"])
except Exception as e:
    st.error(f"Błąd odczytu użytkowników: {e}"); total_users = 0

if total_users == 0 and not st.session_state.get("bootstrap_done"):
    admin_bootstrap_screen(); st.stop()

# ---------- Auth screen ----------
def auth_screen():
    tabs = st.tabs(["🔐 Logowanie", "🆕 Rejestracja", "❓ Reset hasła"])
    with tabs[0]:
        st.subheader("Logowanie")
        email = st.text_input("E-mail (login)", key="login_email")
        password = st.text_input("Hasło", type="password", key="login_password")
        if st.button("Zaloguj", key="login_btn"):
            u, msg = auth_login(st.session_state["engine"], email, password)
            if u: st.session_state["user"] = u; st.success("Zalogowano."); st.rerun()
            else: st.error(msg)
    with tabs[1]:
        st.subheader("Rejestracja")
        if not cfg["app"].get("allow_signup", True):
            st.info("Rejestracja wyłączona przez administratora.")
        else:
            email = st.text_input("E-mail", key="reg_email")
            full = st.text_input("Imię i nazwisko / nazwa", key="reg_fullname")
            pw1 = st.text_input("Hasło", type="password", key="reg_pw1")
            pw2 = st.text_input("Powtórz hasło", type="password", key="reg_pw2")
            if st.button("Utwórz konto", key="reg_create"):
                if not re.match(r"[^@]+@[^@]+\.[^@]+", email or ""): st.error("Podaj prawidłowy e-mail.")
                elif pw1 != pw2 or not pw1: st.error("Hasła nie pasują.")
                else:
                    try:
                        uid = create_user(st.session_state["engine"], email, pw1, full_name=full, is_admin=False, active=False, verified=True)
                        st.success("Konto utworzone. Poczekaj na aktywację przez administratora.")
                    except SQLAlchemyError as e: st.error(f"Nie udało się utworzyć konta: {e}")
    with tabs[2]:
        st.subheader("Reset hasła")
        r_email = st.text_input("E-mail konta", key="reset_email")
        if st.button("Wyślij kod resetu", key="reset_send"):
            u = find_user(st.session_state["engine"], r_email)
            if not u: st.info("Jeśli e-mail istnieje, wyślemy kod.")
            else:
                code, exp = issue_token(st.session_state["engine"], u["id"], purpose="reset", minutes=60)
                st.success("Jeśli e-mail istnieje, kod został wygenerowany (wysyłka e-mail wymaga SMTP w ustawieniach).")
        st.markdown("---")
        code = st.text_input("Kod z e-maila", key="reset_code")
        newp1 = st.text_input("Nowe hasło", type="password", key="reset_pw1")
        newp2 = st.text_input("Powtórz nowe hasło", type="password", key="reset_pw2")
        if st.button("Ustaw nowe hasło", key="reset_apply"):
            if newp1 != newp2 or not newp1: st.error("Hasła nie pasują.")
            else:
                uid, err = consume_token(st.session_state["engine"], r_email, "reset", code)
                if err: st.error(err)
                else:
                    new_hash = hash_password(newp1)
                    with st.session_state["engine"].begin() as c:
                        c.execute(text("UPDATE users SET password_hash=:p WHERE id=:id"), {"p": new_hash, "id": uid})
                    st.success("Hasło zmienione.")

# Init session
if "engine" not in st.session_state: st.session_state["engine"] = None
if "user" not in st.session_state: st.session_state["user"] = None
if "items" not in st.session_state: st.session_state["items"] = []
if "quote_name" not in st.session_state: st.session_state["quote_name"] = ""
if "quote_room" not in st.session_state: st.session_state["quote_room"] = ""
if "quote_desc" not in st.session_state: st.session_state["quote_desc"] = ""
if "client" not in st.session_state: st.session_state["client"] = {"name":"","email":"","phone":"","addr1":"","addr2":"","city":"","postcode":""}
if "quote_date" not in st.session_state: st.session_state["quote_date"] = date.today()
if "calc_vat" not in st.session_state: st.session_state["calc_vat"] = 23.0
if "calc_markup" not in st.session_state: st.session_state["calc_markup"] = 120.0
if "calc_mode" not in st.session_state: st.session_state["calc_mode"] = "Brutto"
if "quote_files_to_attach" not in st.session_state: st.session_state["quote_files_to_attach"] = []

if not st.session_state["user"]:
    # auth screen
    tabs = st.tabs(["🔐 Logowanie", "🆕 Rejestracja", "❓ Reset hasła"])
    with tabs[0]:
        st.subheader("Logowanie")
        email = st.text_input("E-mail (login)", key="login_email")
        password = st.text_input("Hasło", type="password", key="login_password")
        if st.button("Zaloguj", key="login_btn"):
            u, msg = auth_login(st.session_state["engine"], email, password)
            if u: st.session_state["user"] = u; st.success("Zalogowano."); st.rerun()
            else: st.error(msg)
    with tabs[1]:
        st.subheader("Rejestracja")
        if not cfg["app"].get("allow_signup", True):
            st.info("Rejestracja wyłączona przez administratora.")
        else:
            email = st.text_input("E-mail", key="reg_email")
            full = st.text_input("Imię i nazwisko / nazwa", key="reg_fullname")
            pw1 = st.text_input("Hasło", type="password", key="reg_pw1")
            pw2 = st.text_input("Powtórz hasło", type="password", key="reg_pw2")
            if st.button("Utwórz konto", key="reg_create"):
                if not re.match(r"[^@]+@[^@]+\.[^@]+", email or ""): st.error("Podaj prawidłowy e-mail.")
                elif pw1 != pw2 or not pw1: st.error("Hasła nie pasują.")
                else:
                    try:
                        uid = create_user(st.session_state["engine"], email, pw1, full_name=full, is_admin=False, active=False, verified=True)
                        st.success("Konto utworzone. Poczekaj na aktywację przez administratora.")
                    except SQLAlchemyError as e: st.error(f"Nie udało się utworzyć konta: {e}")
    with tabs[2]:
        st.subheader("Reset hasła")
        r_email = st.text_input("E-mail konta", key="reset_email")
        if st.button("Wyślij kod resetu", key="reset_send"):
            u = find_user(st.session_state["engine"], r_email)
            if not u: st.info("Jeśli e-mail istnieje, wyślemy kod.")
            else:
                code, exp = issue_token(st.session_state["engine"], u["id"], purpose="reset", minutes=60)
                st.success("Jeśli e-mail istnieje, kod został wygenerowany (wysyłka e-mail wymaga SMTP w ustawieniach).")
        st.markdown("---")
        code = st.text_input("Kod z e-maila", key="reset_code")
        newp1 = st.text_input("Nowe hasło", type="password", key="reset_pw1")
        newp2 = st.text_input("Powtórz nowe hasło", type="password", key="reset_pw2")
        if st.button("Ustaw nowe hasło", key="reset_apply"):
            if newp1 != newp2 or not newp1: st.error("Hasła nie pasują.")
            else:
                uid, err = consume_token(st.session_state["engine"], r_email, "reset", code)
                if err: st.error(err)
                else:
                    new_hash = hash_password(newp1)
                    with st.session_state["engine"].begin() as c:
                        c.execute(text("UPDATE users SET password_hash=:p WHERE id=:id"), {"p": new_hash, "id": uid})
                    st.success("Hasło zmienione.")
    st.stop()

user = st.session_state["user"]

# ---- Sidebar ----
st.sidebar.write(f"Zalogowano jako: **{user['email']}** {'(admin)' if user['is_admin'] else ''}")
if st.sidebar.button("🚪 Wyloguj", key="logout_btn_v481"):
    st.session_state.clear(); st.rerun()

nav_options = ["🧮 Kalkulator", "📦 Moje materiały", "📁 Oferty", "🧾 Ustawienia wycen"]
if user["is_admin"]:
    nav_options += ["🌐 Materiały (globalne/moje)", "👥 Użytkownicy", "⚙️ System"]

if "nav_request" in st.session_state:
    req = st.session_state.pop("nav_request")
    if req in nav_options:
        st.session_state["nav_page"] = req

default_nav = st.session_state.get("nav_page", "🧮 Kalkulator")
if default_nav not in nav_options: default_nav = "🧮 Kalkulator"
page = st.sidebar.radio("Nawigacja", options=nav_options, index=nav_options.index(default_nav), key="nav_page_v481")

# ----- DB helpers -----
from sqlalchemy import text as SQLT

def list_groups(engine, user_id):
    with engine.begin() as c:
        rows = c.execute(SQLT("SELECT id, name FROM groups WHERE user_id=:u ORDER BY id"), {"u": user_id}).mappings().all()
        return [dict(r) for r in rows]

def list_subcats(engine, user_id, group_id):
    with engine.begin() as c:
        rows = c.execute(SQLT("SELECT id, name FROM subcategories WHERE user_id=:u AND group_id=:g ORDER BY id"),
                         {"u": user_id, "g": group_id}).mappings().all()
        return [dict(r) for r in rows]

def list_personal_materials(engine, user_id, group_id, subcat_id):
    with engine.begin() as c:
        rows = c.execute(SQLT("""SELECT id, name, unit, price, price_type, notes FROM materials
                                 WHERE user_id=:u AND group_id=:g AND subcat_id=:s ORDER BY name"""),
                         {"u": user_id, "g": group_id, "s": subcat_id}).mappings().all()
        return [dict(r) for r in rows]

def list_quotes(engine, user_id, limit=200):
    with engine.begin() as c:
        rows = c.execute(SQLT("""SELECT id, name, room, description, qdate, vat_pct, markup_pct, price_mode,
                                        client_name, client_email, client_phone, client_addr1, client_addr2, client_city, client_postcode,
                                        created_at
                                 FROM quotes
                                 WHERE user_id=:u ORDER BY id DESC LIMIT :lim"""),
                         {"u": user_id, "lim": limit}).mappings().all()
        return [dict(r) for r in rows]

def load_quote(engine, user_id, qid):
    with engine.begin() as c:
        q = c.execute(SQLT("""SELECT id, name, room, description, qdate, vat_pct, markup_pct, price_mode,
                                     client_name, client_email, client_phone, client_addr1, client_addr2, client_city, client_postcode
                              FROM quotes WHERE id=:id AND user_id=:u"""), {"id": qid, "u": user_id}).mappings().first()
        if not q: return None, []
        items = c.execute(SQLT("""SELECT id, group_name, subcategory_name, item_name, unit, qty, waste_pct, unit_price, is_gross
                                  FROM quote_items WHERE quote_id=:q ORDER BY id"""), {"q": qid}).mappings().all()
        it = []
        for r in items:
            it.append({"id": r["id"], "group":r["group_name"],"subcategory":r["subcategory_name"],"name":r["item_name"],
                       "unit":r["unit"],"qty":float(r["qty"]),"waste_pct":float(r["waste_pct"]),
                       "unit_price":float(r["unit_price"]),"is_gross":bool(r["is_gross"])})
        qd = dict(q)
        qd["client"] = {
            "name": q["client_name"], "email": q["client_email"], "phone": q["client_phone"],
            "addr1": q["client_addr1"], "addr2": q["client_addr2"], "city": q["client_city"], "postcode": q["client_postcode"]
        }
        return qd, it

def save_quote(engine, user_id, name, room, desc, qdate, vat, markup, price_mode, items, client=None):
    client = client or {}
    with engine.begin() as c:
        qid = c.execute(SQLT("""INSERT INTO quotes(user_id, name, room, description, qdate, vat_pct, markup_pct, price_mode,
                                client_name, client_email, client_phone, client_addr1, client_addr2, client_city, client_postcode)
                                VALUES (:u,:n,:r,:dsc,:dt,:v,:m,:pm,:cn,:ce,:cp,:a1,:a2,:ct,:pc)"""),
                        {"u":user_id,"n":name,"r":room,"dsc":desc,"dt":qdate,"v":vat,"m":markup,"pm":price_mode,
                         "cn":client.get("name"),"ce":client.get("email"),"cp":client.get("phone"),
                         "a1":client.get("addr1"),"a2":client.get("addr2"),"ct":client.get("city"),"pc":client.get("postcode")}).lastrowid
        for it in items:
            c.execute(SQLT("""INSERT INTO quote_items(quote_id, group_name, subcategory_name, item_name, unit, qty, waste_pct, unit_price, is_gross)
                              VALUES (:q,:g,:s,:i,:u,:qty,:w,:p,:gr)"""),
                      {"q":qid,"g":it["group"],"s":it["subcategory"],"i":it["name"],"u":it["unit"],
                       "qty":it["qty"],"w":it.get("waste_pct",0.0),"p":it["unit_price"],"gr":1 if it["is_gross"] else 0})
        return qid

# --------- Calculator helpers (unchanged) ---------
def compute_totals(items, vat_pct, markup_pct):
    if not items:
        return pd.DataFrame(columns=["group","subcategory","name","unit","qty","waste_pct","qty_eff","price_gross","price_net","val_net","val_gross"]), 0.0, 0.0, 0.0, 0.0, 0.0
    vat = float(vat_pct)/100.0
    rows = []
    net_sum = gross_sum = 0.0
    for it in items:
        qty_eff = float(it["qty"]) * (1.0 + float(it.get("waste_pct",0.0))/100.0)
        price = float(it["unit_price"])
        if it["is_gross"]:
            price_gross = price
            price_net = price / (1.0 + vat) if vat>0 else price
        else:
            price_net = price
            price_gross = price * (1.0 + vat)
        val_net = price_net * qty_eff
        val_gross = price_gross * qty_eff
        net_sum += val_net; gross_sum += val_gross
        rows.append({
            "group": it["group"], "subcategory": it["subcategory"], "name": it["name"], "unit": it["unit"],
            "qty": round(float(it["qty"]),3), "waste_pct": round(float(it.get("waste_pct",0.0)),2),
            "qty_eff": round(qty_eff,3), "price_net": round(price_net,2), "price_gross": round(price_gross,2),
            "val_net": round(val_net,2), "val_gross": round(val_gross,2)
        })
    df = pd.DataFrame(rows)
    markup = float(markup_pct)/100.0
    after_markup_net = net_sum * (1.0 + markup)
    vat_val = after_markup_net * vat
    grand_total = after_markup_net + vat_val
    return df, round(net_sum,2), round(gross_sum,2), round(after_markup_net,2), round(vat_val,2), round(grand_total,2)

def export_xlsx(df, meta):
    out = BytesIO()
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        pd.DataFrame({
            "Nazwa kalkulacji":[meta.get("name","")],
            "Pomieszczenie":[meta.get("room","")],
            "Opis":[meta.get("desc","")],
            "Data":[str(meta.get("date",""))],
            "VAT %":[meta.get("vat","")],
            "Narzut %":[meta.get("markup","")],
            "Klient":[meta.get("client_name","")],
            "E-mail":[meta.get("client_email","")],
            "Telefon":[meta.get("client_phone","")],
            "Adres1":[meta.get("client_addr1","")],
            "Adres2":[meta.get("client_addr2","")],
            "Miasto":[meta.get("client_city","")],
            "Kod":[meta.get("client_postcode","")],
        }).to_excel(writer, index=False, sheet_name="Nagłówek")
        df.rename(columns={
            "group":"Grupa","subcategory":"Podkategoria","name":"Pozycja","unit":"Jm","qty":"Ilość",
            "waste_pct":"Odpady %","qty_eff":"Ilość z odpadem","price_net":"Cena_jm_netto",
            "price_gross":"Cena_jm_brutto","val_net":"Netto","val_gross":"Brutto"
        }).to_excel(writer, index=False, sheet_name="Pozycje")
    out.seek(0); return out

def export_pdf(df, meta, client=None):
    if not REPORTLAB_OK: return None
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.lib.pagesizes import A4
    c = client or {}
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18*mm, rightMargin=18*mm, topMargin=15*mm, bottomMargin=15*mm)
    styles = getSampleStyleSheet()
    H1 = ParagraphStyle('H1', parent=styles['Heading1'], fontSize=16, spaceAfter=6, textColor=colors.HexColor('#0f172a'))
    H2 = ParagraphStyle('H2', parent=styles['Heading2'], fontSize=12, spaceAfter=4, textColor=colors.HexColor('#334155'))
    P = styles['Normal']
    elems = []
    elems.append(Paragraph("WYCENA", H1))
    elems.append(Paragraph(f"Nazwa kalkulacji: <b>{meta.get('name','')}</b>", P))
    room = meta.get('room',''); desc = meta.get('desc','')
    if room: elems.append(Paragraph(f"Pomieszczenie: {room}", P))
    if desc: elems.append(Paragraph(f"Opis: {desc}", P))
    elems.append(Paragraph(f"Data: {meta.get('date','')}", P))
    elems.append(Paragraph(f"VAT: {meta.get('vat','')}% &nbsp;&nbsp; Narzut: {meta.get('markup','')}%", P))
    elems.append(Spacer(1,6))
    if any(c.get(k) for k in ('name','email','phone','addr1','addr2','city','postcode')):
        elems.append(Paragraph("Dane klienta", H2))
        lines = []
        if c.get('name'): lines.append(c['name'])
        adr = ", ".join(filter(None, [c.get('addr1'), c.get('addr2'), c.get('postcode'), c.get('city')]))
        if adr: lines.append(adr)
        contacts = ", ".join(filter(None, [c.get('email'), c.get('phone')]))
        if contacts: lines.append(contacts)
        for ln in lines: elems.append(Paragraph(ln, P))
        elems.append(Spacer(1,6))
    if df is not None and not df.empty:
        dfv = df.copy()
        dfv['Grupa'] = dfv['group']; dfv['Podkategoria'] = dfv['subcategory']
        groups = dfv.groupby(['Grupa','Podkategoria'], sort=False)
        for (g, s), chunk in groups:
            elems.append(Paragraph(f"{g} — {s}", H2))
            tdf = chunk.rename(columns={
                "name":"Pozycja","unit":"Jm","qty":"Ilość","qty_eff":"Ilość z odpadem",
                "price_net":"Cena netto","price_gross":"Cena brutto","val_net":"Netto","val_gross":"Brutto"
            })[["Pozycja","Jm","Ilość","Cena netto","Cena brutto","Netto","Brutto"]]
            data = [list(tdf.columns)] + tdf.values.tolist()
            tbl = Table(data, repeatRows=1)
            tbl.setStyle(TableStyle([
                ("BACKGROUND",(0,0),(-1,0), colors.HexColor("#f1f5f9")),
                ("TEXTCOLOR",(0,0),(-1,0), colors.HexColor("#0f172a")),
                ("GRID",(0,0),(-1,-1), 0.25, colors.HexColor("#cbd5e1")),
                ("FONT",(0,0),(-1,0),"Helvetica-Bold"),
                ("ALIGN",(2,1),(-1,-1),"RIGHT"),
                ("ROWBACKGROUNDS",(0,1),(-1,-1), [colors.white, colors.HexColor("#fafafa")])
            ]))
            elems.append(tbl); elems.append(Spacer(1,4))
    totals = meta.get("totals")
    if totals:
        net_sub, gross_sub, after_markup_net, vat_val, grand_total = totals
        tdata = [
            ["Suma netto (materiały)", f"{net_sub:,.2f} zł"],
            ["Suma brutto (materiały)", f"{gross_sub:,.2f} zł"],
            ["Po narzucie netto", f"{after_markup_net:,.2f} zł"],
            ["VAT", f"{vat_val:,.2f} zł"],
            ["RAZEM BRUTTO", f"{grand_total:,.2f} zł"],
        ]
        from reportlab.platypus import Table, TableStyle
        from reportlab.lib import colors
        t = Table(tdata, colWidths=[90*mm, 60*mm])
        t.setStyle(TableStyle([
            ("GRID",(0,0),(-1,-1),0.25,colors.HexColor("#cbd5e1")),
            ("FONT",(0,0),(-2,-1),"Helvetica"),
            ("FONT",(-1,-1),(-1,-1),"Helvetica-Bold"),
            ("TEXTCOLOR",(0,0),(-1,-1), colors.HexColor("#0f172a")),
            ("BACKGROUND",(0,-1),(-1,-1), colors.HexColor("#e2e8f0")),
            ("ALIGN",(1,0),(1,-1),"RIGHT")
        ]))
        elems.append(Spacer(1,6)); elems.append(t)
    doc.build(elems); out.seek(0); return out

# -------------------- PAGES --------------------
def page_calculator():
    st.subheader("🧮 Kalkulator")
    from sqlalchemy import text as SQLT
    h = st.columns([1,1,1.2,1.2,1.2])
    _ = h[0].button("🧮 Przelicz", key="calc_btn_v481")
    if h[1].button("🧹 Wyczyść", key="clear_btn_v481"):
        st.session_state["items"] = []
        st.session_state["quote_name"] = ""
        st.session_state["quote_room"] = ""
        st.session_state["quote_desc"] = ""
        st.session_state["client"] = {"name":"","email":"","phone":"","addr1":"","addr2":"","city":"","postcode":""}
        st.session_state["quote_files_to_attach"] = []

    qn = h[2].text_input("Nazwa kalkulacji / Klient", value=st.session_state.get("quote_name",""), key="input_quote_name_v481")
    pr = h[3].text_input("Pomieszczenie", value=st.session_state.get("quote_room",""), key="input_quote_room_v481")
    qd = h[4].text_input("Opis", value=st.session_state.get("quote_desc",""), key="input_quote_desc_v481")
    st.session_state["quote_name"] = qn; st.session_state["quote_room"] = pr; st.session_state["quote_desc"] = qd

    st.markdown("##### 👤 Dane klienta")
    cc = st.columns(3)
    st.session_state["client"]["name"] = cc[0].text_input("Nazwa klienta", value=st.session_state["client"].get("name",""), key="c_name_v481")
    st.session_state["client"]["email"] = cc[1].text_input("E-mail", value=st.session_state["client"].get("email",""), key="c_email_v481")
    st.session_state["client"]["phone"] = cc[2].text_input("Telefon", value=st.session_state["client"].get("phone",""), key="c_phone_v481")
    cc2 = st.columns(4)
    st.session_state["client"]["addr1"] = cc2[0].text_input("Adres 1", value=st.session_state["client"].get("addr1",""), key="c_addr1_v481")
    st.session_state["client"]["addr2"] = cc2[1].text_input("Adres 2", value=st.session_state["client"].get("addr2",""), key="c_addr2_v481")
    st.session_state["client"]["city"] = cc2[2].text_input("Miasto", value=st.session_state["client"].get("city",""), key="c_city_v481")
    st.session_state["client"]["postcode"] = cc2[3].text_input("Kod pocztowy", value=st.session_state["client"].get("postcode",""), key="c_post_v481")

    defs = get_user_defaults(st.session_state["engine"], user["id"])
    st.caption(f"Ustawienia wycen: **VAT {defs['vat_pct']}%**, **Narzut {defs['markup_pct']}%**, **Ceny: {defs['price_mode']}** (zmienisz w: *🧾 Ustawienia wycen*).")

    st.markdown("##### 📎 Załączniki (PDF) do zapisania z ofertą")
    upl = st.file_uploader("Dodaj pliki PDF (opcjonalnie)", type=["pdf"], accept_multiple_files=True, key="calc_pdf_upl_v481")
    if upl:
        st.session_state["quote_files_to_attach"] = upl
        st.info(f"Wybrano {len(upl)} plik(ów). Zostaną zapisane razem z ofertą.")

    with st.container(border=True):
        groups = list_groups(st.session_state["engine"], user["id"])
        if not groups:
            st.info("Najpierw dodaj grupę i podkategorię w **📦 Moje materiały**.")
        else:
            tab_labels = [g["name"] for g in groups]
            tabs = st.tabs(tab_labels)
            for idx, g in enumerate(groups):
                with tabs[idx]:
                    subs = list_subcats(st.session_state["engine"], user["id"], g["id"])
                    if not subs:
                        st.info("Brak podkategorii, dodaj w 📦 Moje materiały.")
                        continue
                    sub_names = [s["name"] for s in subs]
                    sel_sub = st.selectbox("Podkategoria", options=sub_names, key=f"calc_sub_{g['id']}_v481")
                    sub_row = next(s for s in subs if s["name"] == sel_sub)
                    mats = list_personal_materials(st.session_state["engine"], user["id"], g["id"], sub_row["id"])
                    if not mats:
                        st.info("Brak materiałów w tej podkategorii.")
                    else:
                        options = [f"{m['name']} ({m['unit']}, {m['price']} {m['price_type']})" for m in mats]
                        pick = st.selectbox("Materiał", options=options, key=f"calc_mat_{g['id']}_v481")
                        m = mats[options.index(pick)]
                        c1,c2,c3 = st.columns([1,1,1])
                        qty = c1.number_input(f"Ilość ({m['unit']})", min_value=0.0, step=1.0, value=1.0, key=f"qty_{g['id']}_v481")
                        price_override = c2.text_input(f"Nadpisz cenę/jm ({m['price_type']})", value="", key=f"price_override_{g['id']}_v481")
                        name_override = c3.text_input("Nazwa pozycji (opcjonalnie)", value="", key=f"name_override_{g['id']}_v481")
                        if st.button("➕ Dodaj pozycję", key=f"add_item_{g['id']}_v481"):
                            unit_price = float(price_override) if price_override.strip() else float(m["price"])
                            st.session_state["items"].append({
                                "group": g["name"], "subcategory": sel_sub, "name": name_override.strip() or m["name"],
                                "unit": m["unit"], "qty": float(qty), "waste_pct": 0.0,
                                "unit_price": unit_price, "is_gross": (m["price_type"] == "Brutto")
                            })
                            st.success("Dodano.")

    df, net_sub, gross_sub, after_markup_net, vat_val, grand_total = compute_totals(
        st.session_state["items"], st.session_state["calc_vat"], st.session_state["calc_markup"]
    )
    if not df.empty:
        show_cols = ["group","subcategory","name","unit","qty","qty_eff","price_net","price_gross","val_net","val_gross"]
        st.dataframe(df[show_cols].rename(columns={
            "group":"Grupa","subcategory":"Podkategoria","name":"Pozycja","unit":"Jm","qty":"Ilość",
            "qty_eff":"Ilość z odpadem","price_net":"Cena_jm_netto","price_gross":"Cena_jm_brutto",
            "val_net":"Wartość netto","val_gross":"Wartość brutto"
        }), use_container_width=True, hide_index=True)
        del_idx = st.number_input("Usuń pozycję nr (1..N)", min_value=0, step=1, value=0, key="del_idx_calc_v481")
        if st.button("🗑️ Usuń pozycję", key="del_btn_calc_v481"):
            if 1 <= del_idx <= len(st.session_state["items"]):
                st.session_state["items"].pop(del_idx-1); st.warning("Usunięto."); st.rerun()

        s1,s2,s3 = st.columns(3)
        s1.metric("Suma netto (materiały)", f"{net_sub:,.2f} zł")
        s2.metric("Suma brutto (materiały)", f"{gross_sum:,.2f} zł") if (gross_sum:=gross_sub) else s2.metric("Suma brutto (materiały)", f"{gross_sub:,.2f} zł")
        s3.metric("Po narzucie netto", f"{after_markup_net:,.2f} zł")
        s4,s5 = st.columns(2)
        s4.metric("VAT kwota", f"{vat_val:,.2f} zł")
        s5.metric("Razem brutto", f"{grand_total:,.2f} zł")

        e1,e2 = st.columns(2)
        if e1.button("💾 Zapisz ofertę do DB", key="save_quote_btn_v481"):
            try:
                qid = save_quote(st.session_state["engine"], user["id"],
                                 st.session_state["quote_name"] or "Kalkulacja",
                                 st.session_state["quote_room"],
                                 st.session_state["quote_desc"],
                                 st.session_state["quote_date"],
                                 st.session_state["calc_vat"], st.session_state["calc_markup"],
                                 st.session_state["calc_mode"], st.session_state["items"],
                                 st.session_state["client"])
                files = st.session_state.get("quote_files_to_attach") or []
                attached = 0
                for f in files:
                    try:
                        if f.type != "application/pdf": continue
                        add_quote_file(st.session_state["engine"], qid, f.name, f.type, f.getbuffer())
                        attached += 1
                    except Exception as ex:
                        st.warning(f"Nie zapisano pliku {getattr(f,'name','')}: {ex}")
                st.session_state["quote_files_to_attach"] = []
                st.success(f"Zapisano ofertę (ID: {qid}). Załączników: {attached}.")
            except Exception as e:
                st.error(f"Nie udało się zapisać oferty: {e}")
        xlsx = export_xlsx(df, {
            "name": st.session_state["quote_name"],
            "room": st.session_state["quote_room"],
            "desc": st.session_state["quote_desc"],
            "date": st.session_state["quote_date"],
            "vat": st.session_state["calc_vat"],
            "markup": st.session_state["calc_markup"],
            "client_name": st.session_state["client"].get("name"),
            "client_email": st.session_state["client"].get("email"),
            "client_phone": st.session_state["client"].get("phone"),
            "client_addr1": st.session_state["client"].get("addr1"),
            "client_addr2": st.session_state["client"].get("addr2"),
            "client_city": st.session_state["client"].get("city"),
            "client_postcode": st.session_state["client"].get("postcode"),
        })
        st.download_button("📊 Pobierz XLSX", data=xlsx, file_name=f"wycena_{st.session_state['quote_name'] or 'kalkulacja'}.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="dl_xlsx_v481")
        pdf = export_pdf(df, {
            "name": st.session_state["quote_name"],
            "room": st.session_state["quote_room"],
            "desc": st.session_state["quote_desc"],
            "date": st.session_state["quote_date"],
            "vat": st.session_state["calc_vat"],
            "markup": st.session_state["calc_markup"],
            "totals": (net_sub, gross_sub, after_markup_net, vat_val, grand_total)
        }, client=st.session_state["client"])
        if pdf: st.download_button("📄 Pobierz PDF", data=pdf, file_name=f"wycena_{st.session_state['quote_name'] or 'kalkulacja'}.pdf", mime="application/pdf", key="dl_pdf_v481")
    else:
        st.info("Brak pozycji — skorzystaj z zakładek grup powyżej.")

# ---- Files helpers for quotes ----
from sqlalchemy import text as SQLT2
def add_quote_file(engine, quote_id: int, filename: str, mime: str, data_bytes: bytes):
    if not (filename and mime and data_bytes is not None): return
    with engine.begin() as c:
        c.execute(SQLT2("""INSERT INTO quote_files(quote_id, filename, mime, data) VALUES (:q,:f,:m,:d)"""),
                  {"q": int(quote_id), "f": filename[:255], "m": mime[:64], "d": data_bytes})

def list_quote_files(engine, quote_id: int):
    with engine.begin() as c:
        rows = c.execute(SQLT2("""SELECT id, filename, mime, OCTET_LENGTH(data) AS size, uploaded_at
                                 FROM quote_files WHERE quote_id=:q ORDER BY id DESC"""),
                         {"q": int(quote_id)}).mappings().all()
        return [dict(r) for r in rows]

def get_quote_file(engine, file_id: int):
    with engine.begin() as c:
        row = c.execute(SQLT2("""SELECT filename, mime, data FROM quote_files WHERE id=:id"""),
                        {"id": int(file_id)}).first()
        if not row: return None, None, None
        return row[0], row[1], row[2]

def delete_quote_file(engine, file_id: int):
    with engine.begin() as c:
        c.execute(SQLT2("DELETE FROM quote_files WHERE id=:id"), {"id": int(file_id)})

def page_my_materials():
    st.subheader("📦 Moje materiały")
    from sqlalchemy import text as SQLT
    def add_group(engine, user_id, name):
        name = (name or "").strip()
        if not name: return None, False
        with engine.begin() as c:
            row = c.execute(SQLT("SELECT id FROM groups WHERE user_id=:u AND name=:n"), {"u": user_id, "n": name}).mappings().first()
            if row: return int(row["id"]), False
            gid = c.execute(SQLT("INSERT INTO groups(user_id, name) VALUES (:u,:n)"), {"u": user_id, "n": name}).lastrowid
            return int(gid), True
    def rename_group(engine, user_id, group_id, new_name):
        with engine.begin() as c:
            c.execute(SQLT("UPDATE groups SET name=:n WHERE id=:id AND user_id=:u"), {"n": new_name, "id": group_id, "u": user_id})
    def delete_group(engine, user_id, group_id):
        with engine.begin() as c:
            c.execute(SQLT("DELETE FROM groups WHERE id=:id AND user_id=:u"), {"id": group_id, "u": user_id})
    def add_subcat(engine, user_id, group_id, name):
        name = (name or "").strip()
        if not name: return None, False
        with engine.begin() as c:
            row = c.execute(SQLT("SELECT id FROM subcategories WHERE user_id=:u AND group_id=:g AND name=:n"),
                            {"u": user_id, "g": group_id, "n": name}).mappings().first()
            if row: return int(row["id"]), False
            try:
                sid = c.execute(SQLT("INSERT INTO subcategories(user_id, group_id, name) VALUES (:u,:g,:n)"),
                                {"u": user_id, "g": group_id, "n": name}).lastrowid
                return int(sid), True
            except IntegrityError:
                return None, False
    def delete_subcat(engine, user_id, subcat_id):
        with engine.begin() as c:
            c.execute(SQLT("DELETE FROM subcategories WHERE id=:id AND user_id=:u"), {"id": subcat_id, "u": user_id})
    def list_personal_materials(engine, user_id, group_id, subcat_id):
        with engine.begin() as c:
            rows = c.execute(SQLT("""SELECT id, name, unit, price, price_type, notes FROM materials
                                     WHERE user_id=:u AND group_id=:g AND subcat_id=:s ORDER BY name"""),
                             {"u": user_id, "g": group_id, "s": subcat_id}).mappings().all()
            return [dict(r) for r in rows]
    def upsert_material(engine, user_id, mat_id, group_id, subcat_id, name, unit, price, price_type, notes):
        with engine.begin() as c:
            if mat_id:
                c.execute(SQLT("""UPDATE materials SET name=:n, unit=:u, price=:p, price_type=:t, notes=:no
                                  WHERE id=:id AND user_id=:uid"""),
                          {"n":name,"u":unit,"p":price,"t":price_type,"no":notes,"id":mat_id,"uid":user_id})
            else:
                c.execute(SQLT("""INSERT INTO materials(user_id, group_id, subcat_id, name, unit, price, price_type, notes)
                                  VALUES (:uid,:g,:s,:n,:u,:p,:t,:no)"""),
                          {"uid":user_id,"g":group_id,"s":subcat_id,"n":name,"u":unit,"p":price,"t":price_type,"no":notes})
    groups = list_groups(st.session_state["engine"], user["id"])
    g_names = [g["name"] for g in groups]

    with st.form("add_group_form_v481"):
        st.markdown("#### ➕ Dodaj grupę")
        ng = st.text_input("Nazwa nowej grupy", key="new_group_name_v481")
        submit = st.form_submit_button("Zapisz grupę")
        if submit:
            gid, created = add_group(st.session_state["engine"], user["id"], ng)
            if created: st.success("Dodano grupę."); st.rerun()
            else: st.info("Taka grupa już istnieje.")

    if groups:
        st.markdown("#### Grupy")
        sel_g = st.selectbox("Wybierz grupę", options=g_names, key="sel_group_mm_v481")
        sel_g_row = next((g for g in groups if g["name"] == sel_g), None)
        gc1,gc2,gc3 = st.columns([2,1,1])
        new_name = gc1.text_input("Zmień nazwę grupy", value=sel_g, key="rename_group_name_v481")
        if gc2.button("✏️ Zmień", key="rename_group_btn_v481"): rename_group(st.session_state["engine"], user["id"], sel_g_row["id"], new_name.strip() or sel_g); st.success("Zmieniono nazwę."); st.rerun()
        if gc3.button("🗑️ Usuń grupę", key="del_group_btn_v481"): delete_group(st.session_state["engine"], user["id"], sel_g_row["id"]); st.success("Usunięto grupę."); st.rerun()

        st.markdown("#### Podkategorie")
        subs = list_subcats(st.session_state["engine"], user["id"], sel_g_row["id"])
        s_names = [s["name"] for s in subs]
        sel_s = st.selectbox("Wybierz podkategorię", options=s_names or ["(brak)"], key="sel_sub_mm_v481")
        with st.form("add_sub_form_v481"):
            ns = st.text_input("Nazwa nowej podkategorii", key="new_sub_name_v481")
            add_s = st.form_submit_button("Zapisz podkategorię")
            if add_s:
                sid, created = add_subcat(st.session_state["engine"], user["id"], sel_g_row["id"], ns.strip())
                if created: st.success("Dodano podkategorię."); st.rerun()
                else: st.info("Taka podkategoria już istnieje w tej grupie.")
        if subs and st.button("🗑️ Usuń wybraną podkategorię", key="del_sub_btn_v481"):
            sub_row = next((s for s in subs if s["name"] == sel_s), None)
            if sub_row: delete_subcat(st.session_state["engine"], user["id"], sub_row["id"]); st.success("Usunięto podkategorię."); st.rerun()

        st.markdown("#### Materiały")
        sel_s_row = next((s for s in subs if s["name"] == sel_s), None)
        if sel_s_row:
            mats = list_personal_materials(st.session_state["engine"], user["id"], sel_g_row["id"], sel_s_row["id"])
            if mats:
                dfm = pd.DataFrame(mats).rename(columns={"name":"Nazwa","unit":"Jm","price":"Cena","price_type":"Rodzaj","notes":"Notatki","id":"ID"})
                st.dataframe(dfm[["ID","Nazwa","Jm","Cena","Rodzaj","Notatki"]], use_container_width=True, hide_index=True)
                st.markdown("##### ✏️ Edytuj materiał")
                names = [f"{m['name']} (ID {m['id']})" for m in mats]
                sel = st.selectbox("Materiał do edycji", options=names, key="mm_edit_pick_v481")
                m = mats[names.index(sel)]
                ecols = st.columns(5)
                ename = ecols[0].text_input("Nazwa", value=m["name"], key="mm_edit_name_v481")
                eunit = ecols[1].text_input("Jm", value=m["unit"], key="mm_edit_unit_v481")
                eprice = ecols[2].number_input("Cena", min_value=0.0, step=0.01, value=float(m["price"]), key="mm_edit_price_v481")
                etype = ecols[3].selectbox("Rodzaj", options=["Brutto","Netto"], index=["Brutto","Netto"].index(m["price_type"]), key="mm_edit_type_v481")
                enotes = ecols[4].text_input("Notatki", value=m["notes"] or "", key="mm_edit_notes_v481")
                b1,b2 = st.columns(2)
                if b1.button("💾 Zapisz zmiany", key="mm_edit_save_v481"):
                    upsert_material(st.session_state["engine"], user["id"], m["id"], sel_g_row["id"], sel_s_row["id"], ename.strip(), eunit.strip(), float(eprice), etype, enotes.strip())
                    st.success("Zapisano."); st.rerun()
                if b2.button("🗑️ Usuń materiał", key="mm_edit_del_v481"):
                    with st.session_state["engine"].begin() as c:
                        c.execute(text("DELETE FROM materials WHERE id=:id AND user_id=:u"), {"id": m["id"], "u": user["id"]})
                    st.success("Usunięto materiał."); st.rerun()
        else:
            st.info("Wybierz lub dodaj podkategorię.")
    else:
        st.info("Brak grup — dodaj pierwszą powyżej.")

def page_materials_unified():
    scope = st.radio("Zakres edycji", options=["Moje materiały"] + (["Globalne"] if user.get("is_admin") else []), horizontal=True, key="gmat_scope_v481")
    is_global = (scope == "Globalne")
    st.subheader("🌐 Materiały — edycja tabelaryczna" + (" (GLOBALNE)" if is_global else " (MOJE)"))
    with st.session_state["engine"].begin() as c:
        rows = c.execute(SQLT(f"""
            SELECT m.id AS ID, g.name AS Grupa, s.name AS Podkategoria,
                   m.name AS Nazwa, m.unit AS Jm, m.price AS Cena, m.price_type AS Rodzaj, m.notes AS Notatki
            FROM materials m
            JOIN groups g ON g.id=m.group_id
            JOIN subcategories s ON s.id=m.subcat_id
            WHERE m.user_id {'IS NULL' if is_global else '= :uid'} AND g.user_id {'IS NULL' if is_global else '= :uid'} AND s.user_id {'IS NULL' if is_global else '= :uid'}
            ORDER BY g.name, s.name, m.name
        """), {} if is_global else {"uid": user["id"]}).mappings().all()
    df = pd.DataFrame([dict(r) for r in rows]) if rows else pd.DataFrame(columns=["ID","Grupa","Podkategoria","Nazwa","Jm","Cena","Rodzaj","Notatki"])
    stage_key = "gmat_import_df_v481_global" if is_global else "gmat_import_df_v481_mine"
    if st.session_state.get(stage_key) is not None:
        st.info("Wczytano dane z pliku — zapisz, aby utrwalić w DB."); df = st.session_state[stage_key]
    ed = st.data_editor(
        df, num_rows="dynamic", use_container_width=True, hide_index=True, key=f"gmat_editor_{'glob' if is_global else 'mine'}_v481",
        column_config={
            "ID": st.column_config.NumberColumn("ID", disabled=True),
            "Grupa": st.column_config.TextColumn("Grupa"),
            "Podkategoria": st.column_config.TextColumn("Podkategoria"),
            "Nazwa": st.column_config.TextColumn("Nazwa"),
            "Jm": st.column_config.TextColumn("Jm"),
            "Cena": st.column_config.NumberColumn("Cena", step=0.01, format="%.2f"),
            "Rodzaj": st.column_config.SelectboxColumn("Rodzaj", options=["Brutto","Netto"], default="Brutto"),
            "Notatki": st.column_config.TextColumn("Notatki"),
        }
    )
    c1,c2,c3,c4 = st.columns(4)
    if c1.button("💾 Zapisz w DB", key=f"gmat_save_{'glob' if is_global else 'mine'}_v481"):
        try:
            with st.session_state["engine"].begin() as c:
                def ensure_group(name):
                    name = (name or "").strip()
                    if not name: return None
                    row = c.execute(SQLT("SELECT id FROM groups WHERE user_id {} AND name=:n".format("IS NULL" if is_global else "= :u")),
                                    {"n":name, "u":user["id"]} if not is_global else {"n":name}).mappings().first()
                    if row: return int(row["id"])
                    gid = c.execute(SQLT("INSERT INTO groups(user_id, name) VALUES (:uid, :n)"),
                                    {"uid": None if is_global else user["id"], "n": name}).lastrowid
                    return int(gid)
                def ensure_sub(gid, name):
                    name = (name or "").strip()
                    if not name or not gid: return None
                    row = c.execute(SQLT("SELECT id FROM subcategories WHERE user_id {} AND group_id=:g AND name=:n".format("IS NULL" if is_global else "= :u")),
                                    {"g":gid,"n":name,"u":user["id"]} if not is_global else {"g":gid,"n":name}).mappings().first()
                    if row: return int(row["id"])
                    try:
                        sid = c.execute(SQLT("INSERT INTO subcategories(user_id, group_id, name) VALUES (:uid,:g,:n)"),
                                        {"uid": None if is_global else user["id"], "g": gid, "n": name}).lastrowid
                        return int(sid)
                    except IntegrityError:
                        # In case of race/parallel save, re-read
                        row = c.execute(SQLT("SELECT id FROM subcategories WHERE user_id {} AND group_id=:g AND name=:n".format("IS NULL" if is_global else "= :u")),
                                        {"g":gid,"n":name,"u":user["id"]} if not is_global else {"g":gid,"n":name}).mappings().first()
                        return int(row["id"]) if row else None
                for _, r in ed.iterrows():
                    g = (r.get("Grupa") or "").strip(); s = (r.get("Podkategoria") or "").strip(); n = (r.get("Nazwa") or "").strip()
                    if not (g and s and n): continue
                    gid = ensure_group(g); sid = ensure_sub(gid, s)
                    unit = (r.get("Jm") or "szt").strip()
                    price = float(r.get("Cena") or 0.0)
                    ptype = (r.get("Rodzaj") or "Brutto").strip()
                    notes = (r.get("Notatki") or "").strip()
                    if r.get("ID"):
                        c.execute(SQLT("UPDATE materials SET group_id=:g, subcat_id=:s, name=:n, unit=:u, price=:p, price_type=:t, notes=:no WHERE id=:id AND user_id {}"
                                       .format("IS NULL" if is_global else "= :uid")),
                                  {"g":gid,"s":sid,"n":n,"u":unit,"p":price,"t":ptype,"no":notes,"id":int(r["ID"]), "uid": user["id"]} if not is_global else
                                  {"g":gid,"s":sid,"n":n,"u":unit,"p":price,"t":ptype,"no":notes,"id":int(r["ID"])})
                    else:
                        c.execute(SQLT("INSERT INTO materials(user_id, group_id, subcat_id, name, unit, price, price_type, notes) VALUES (:uid,:g,:s,:n,:u,:p,:t,:no)"),
                                  {"uid": None if is_global else user["id"],"g":gid,"s":sid,"n":n,"u":unit,"p":price,"t":ptype,"no":notes})
            if stage_key in st.session_state: del st.session_state[stage_key]
            st.success("Zapisano."); st.rerun()
        except Exception as e:
            st.error(f"Nie udało się zapisać: {e}")
    def exp_xlsx(dfv):
        out = BytesIO()
        with pd.ExcelWriter(out, engine="openpyxl") as w:
            dfv.to_excel(w, index=False, sheet_name="Materialy")
        out.seek(0); return out
    c2.download_button("📤 Eksport XLSX", data=exp_xlsx(ed), file_name=f"materialy_{'globalne' if is_global else 'moje'}.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"gmat_exp_{'glob' if is_global else 'mine'}_v481")
    upl = c3.file_uploader("📥 Import XLSX/CSV", type=["xlsx","csv"], key=f"gmat_upl_{'glob' if is_global else 'mine'}_v481")
    if upl is not None:
        try:
            df_new = pd.read_excel(upl) if upl.name.lower().endswith(".xlsx") else pd.read_csv(upl)
            rename = {
                "ID":"ID","Grupa":"Grupa","Podkategoria":"Podkategoria","Nazwa":"Nazwa","Jm":"Jm","Cena":"Cena","Rodzaj":"Rodzaj","Notatki":"Notatki",
                "group":"Grupa","subcategory":"Podkategoria","name":"Nazwa","unit":"Jm","price":"Cena","price_type":"Rodzaj","notes":"Notatki","id":"ID"
            }
            for k,v in list(rename.items()):
                if k in df_new.columns: df_new.rename(columns={k:v}, inplace=True)
            for col in ["ID","Grupa","Podkategoria","Nazwa","Jm","Cena","Rodzaj","Notatki"]:
                if col not in df_new.columns: df_new[col] = None
            st.session_state[stage_key] = df_new[["ID","Grupa","Podkategoria","Nazwa","Jm","Cena","Rodzaj","Notatki"]]
            st.success("Zaimportowano — podgląd w tabeli, kliknij „Zapisz w DB”."); st.rerun()
        except Exception as e:
            st.error(f"Import nieudany: {e}")
    del_ids = c4.text_input("ID do usunięcia (np. 10,11,12)", key=f"gmat_del_ids_{'glob' if is_global else 'mine'}_v481")
    if c4.button("🗑️ Usuń", key=f"gmat_del_btn_{'glob' if is_global else 'mine'}_v481"):
        try:
            ids = [int(x.strip()) for x in (del_ids or "").split(",") if x.strip().isdigit()]
            if ids:
                with st.session_state["engine"].begin() as c:
                    for i in ids:
                        c.execute(SQLT("DELETE FROM materials WHERE id=:id AND user_id {}".format("IS NULL" if is_global else "= :uid")),
                                  {"id": i, "uid": user["id"]} if not is_global else {"id": i})
                st.success(f"Usunięto: {ids}"); st.rerun()
            else:
                st.info("Brak poprawnych ID.")
        except Exception as e:
            st.error(f"Usuwanie nieudane: {e}")

def page_quotes():
    st.subheader("📁 Oferty")
    qs = list_quotes(st.session_state["engine"], user["id"], limit=500)
    if not qs:
        st.info("Brak zapisanych ofert.")
    else:
        dfq = pd.DataFrame(qs).rename(columns={
            "id":"ID","name":"Nazwa","room":"Pomieszczenie","description":"Opis","qdate":"Data",
            "vat_pct":"VAT","markup_pct":"Narzut","price_mode":"Ceny",
            "client_name":"Klient","client_email":"E-mail","client_phone":"Telefon",
            "client_addr1":"Adres1","client_addr2":"Adres2","client_city":"Miasto","client_postcode":"Kod","created_at":"Utworzono"
        })
        st.dataframe(dfq, hide_index=True, use_container_width=True)
        sel_id = st.number_input("ID do wczytania", min_value=1, step=1, value=int(dfq["ID"].iloc[0]) if not dfq.empty else 1, key="load_qid_v481")
        lc1, lc2 = st.columns(2)
        if lc1.button("📥 Wczytaj ofertę", key="load_quote_btn_v481"):
            q, items = load_quote(st.session_state["engine"], user["id"], sel_id)
            if not q: st.error("Nie znaleziono oferty o podanym ID.")
            else:
                st.session_state["quote_name"] = q.get("name","")
                st.session_state["quote_room"] = q.get("room","")
                st.session_state["quote_desc"] = q.get("description","")
                st.session_state["quote_date"] = q["qdate"]
                st.session_state["calc_vat"] = float(q["vat_pct"])
                st.session_state["calc_markup"] = float(q["markup_pct"])
                st.session_state["calc_mode"] = q["price_mode"]
                st.session_state["items"] = items
                st.session_state["client"] = q.get("client", st.session_state.get("client", {}))
                st.session_state["nav_request"] = "🧮 Kalkulator"
                st.success("Wczytano ofertę — przełączam do kalkulatora..."); st.rerun()

        st.markdown("---")
        st.markdown("### 📎 Załączniki PDF do oferty")
        up = st.file_uploader("Dodaj pliki PDF do wybranego ID", type=["pdf"], accept_multiple_files=True, key="quote_upl_pdf_v481")
        if lc2.button("⬆️ Zapisz załączniki do tego ID", key="quote_save_files_btn_v481"):
            if not up:
                st.warning("Nie wybrano plików.")
            else:
                saved = 0
                for f in up:
                    try:
                        if f.type != "application/pdf":
                            st.warning(f"Pominięto {f.name} (nie PDF)."); continue
                        add_quote_file(st.session_state["engine"], int(sel_id), f.name, f.type, f.getbuffer()); saved += 1
                    except Exception as e:
                        st.warning(f"Nie zapisano {f.name}: {e}")
                st.success(f"Zapisano {saved} plik(ów) do oferty {int(sel_id)}.")

        files = list_quote_files(st.session_state["engine"], int(sel_id))
        if files:
            st.markdown("#### Pliki w ofercie")
            for f in files:
                c1,c2,c3,c4 = st.columns([3,2,2,2])
                c1.write(f"**{f['filename']}** ({int(f['size'] or 0)} B)")
                c2.write(f['uploaded_at'])
                name, mime, data = get_quote_file(st.session_state["engine"], int(f["id"]))
                c3.download_button("⬇️ Pobierz", data=data or b"", file_name=name or "plik.pdf", mime=mime or "application/pdf", key=f"dl_file_{f['id']}_v481")
                if c4.button("🗑️ Usuń", key=f"del_file_{f['id']}_v481"):
                    try:
                        delete_quote_file(st.session_state["engine"], int(f["id"])); st.success("Usunięto."); st.rerun()
                    except Exception as e:
                        st.error(f"Nie udało się usunąć: {e}")
        else:
            st.info("Brak załączników dla tej oferty.")

        st.markdown("---")
        st.markdown("### ✏️ Edycja zbiorcza ofert (nagłówki)")
        ed = st.data_editor(dfq.drop(columns=["Utworzono"]), use_container_width=True, num_rows="dynamic", hide_index=True, key="quotes_editor_v481")
        qc1,qc2,qc3 = st.columns(3)
        if qc1.button("💾 Zapisz nagłówki", key="quotes_hdr_save_v481"):
            try:
                with st.session_state["engine"].begin() as c:
                    for _, r in ed.iterrows():
                        if pd.isna(r["ID"]): continue
                        c.execute(SQLT("""UPDATE quotes SET
                                          name=:n, room=:r, description=:d, qdate=:dt, vat_pct=:v, markup_pct=:m, price_mode=:pm,
                                          client_name=:cn, client_email=:ce, client_phone=:cp, client_addr1=:a1, client_addr2=:a2, client_city=:ct, client_postcode=:pc
                                          WHERE id=:id AND user_id=:u"""),
                                  {"n":r["Nazwa"],"r":r["Pomieszczenie"],"d":r["Opis"],"dt":r["Data"],"v":float(r["VAT"]),
                                   "m":float(r["Narzut"]),"pm":r["Ceny"],
                                   "cn":r.get("Klient"),"ce":r.get("E-mail"),"cp":r.get("Telefon"),
                                   "a1":r.get("Adres1"),"a2":r.get("Adres2"),"ct":r.get("Miasto"),"pc":r.get("Kod"),
                                   "id":int(r["ID"]),"u":user["id"]})
                st.success("Zapisano nagłówki.")
            except Exception as e:
                st.error(f"Nie udało się zapisać: {e}")

        def exp_quotes_xlsx(dfv):
            out = BytesIO()
            with pd.ExcelWriter(out, engine="openpyxl") as w:
                dfv.to_excel(w, index=False, sheet_name="Oferty")
            out.seek(0); return out
        qc2.download_button("📤 Eksport XLSX (oferty)", data=exp_quotes_xlsx(ed), file_name="oferty.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="quotes_exp_xlsx_v481")

        upl = qc3.file_uploader("📥 Import XLSX/CSV (oferty)", type=["xlsx","csv"], key="quotes_upl_v481")
        if upl is not None:
            try:
                df_new = pd.read_excel(upl) if upl.name.lower().endswith(".xlsx") else pd.read_csv(upl)
                for col in ["ID","Nazwa","Pomieszczenie","Opis","Data","VAT","Narzut","Ceny","Klient","E-mail","Telefon","Adres1","Adres2","Miasto","Kod"]:
                    if col not in df_new.columns: df_new[col] = None
                with st.session_state["engine"].begin() as c:
                    for _, r in df_new.iterrows():
                        if pd.isna(r["ID"]):
                            c.execute(SQLT("""INSERT INTO quotes(user_id,name,qdate,vat_pct,markup_pct,price_mode,room,description,
                                        client_name,client_email,client_phone,client_addr1,client_addr2,client_city,client_postcode)
                                        VALUES(:u,:n,:dt,:v,:m,:pm,:r,:d,:cn,:ce,:cp,:a1,:a2,:ct,:pc)"""),
                                      {"u":user["id"],"n":r["Nazwa"] or "Nowa oferta","dt":r["Data"] or date.today(),
                                       "v":float(r.get("VAT") or 23.0),"m":float(r.get("Narzut") or 120.0),"pm":r.get("Ceny") or "Brutto",
                                       "r":r.get("Pomieszczenie"),"d":r.get("Opis"),
                                       "cn":r.get("Klient"),"ce":r.get("E-mail"),"cp":r.get("Telefon"),
                                       "a1":r.get("Adres1"),"a2":r.get("Adres2"),"ct":r.get("Miasto"),"pc":r.get("Kod")})
                        else:
                            c.execute(SQLT("""UPDATE quotes SET name=:n, qdate=:dt, vat_pct=:v, markup_pct=:m, price_mode=:pm,
                                              room=:r, description=:d, client_name=:cn, client_email=:ce, client_phone=:cp,
                                              client_addr1=:a1, client_addr2=:a2, client_city=:ct, client_postcode=:pc
                                              WHERE id=:id AND user_id=:u"""),
                                      {"n":r["Nazwa"],"dt":r["Data"],"v":float(r["VAT"]),"m":float(r["Narzut"]),"pm":r["Ceny"],
                                       "r":r["Pomieszczenie"],"d":r["Opis"],
                                       "cn":r.get("Klient"),"ce":r.get("E-mail"),"cp":r.get("Telefon"),
                                       "a1":r.get("Adres1"),"a2":r.get("Adres2"),"ct":r.get("Miasto"),"pc":r.get("Kod"),
                                       "id":int(r["ID"]),"u":user["id"]})
                st.success("Zaimportowano oferty."); st.rerun()
            except Exception as e:
                st.error(f"Import nieudany: {e}")

        st.markdown("---")
        st.markdown("### ✏️ Edycja pozycji wybranej oferty")
        qid_items = st.number_input("ID oferty do edycji pozycji", min_value=1, step=1, value=int(dfq["ID"].iloc[0]) if not dfq.empty else 1, key="qid_items_v481")
        q_meta, q_items = load_quote(st.session_state["engine"], user["id"], int(qid_items))
        if q_meta:
            df_items = pd.DataFrame(q_items) if q_items else pd.DataFrame(columns=["id","group","subcategory","name","unit","qty","waste_pct","unit_price","is_gross"])
            df_items = df_items.rename(columns={"id":"ID","group":"Grupa","subcategory":"Podkategoria","name":"Pozycja","unit":"Jm","qty":"Ilość","waste_pct":"Odpady %","unit_price":"Cena","is_gross":"Brutto?"})
            ed_i = st.data_editor(df_items, use_container_width=True, num_rows="dynamic", hide_index=True, key="qi_editor_v481")
            ic1,ic2,ic3 = st.columns(3)
            if ic1.button("💾 Zapisz pozycje", key="qi_save_v481"):
                try:
                    with st.session_state["engine"].begin() as c:
                        c.execute(SQLT("DELETE FROM quote_items WHERE quote_id=:q"), {"q": int(qid_items)})
                        for _, r in ed_i.iterrows():
                            if not str(r.get("Pozycja","")).strip(): continue
                            c.execute(SQLT("""INSERT INTO quote_items(quote_id, group_name, subcategory_name, item_name, unit, qty, waste_pct, unit_price, is_gross)
                                              VALUES (:q,:g,:s,:i,:u,:qty,:w,:p,:gr)"""),
                                      {"q":int(qid_items),"g":r.get("Grupa") or "", "s":r.get("Podkategoria") or "", "i":r["Pozycja"],
                                       "u":r.get("Jm") or "szt","qty":float(r.get("Ilość") or 0), "w":float(r.get("Odpady %") or 0),
                                       "p":float(r.get("Cena") or 0), "gr":1 if bool(r.get("Brutto?")) else 0})
                    st.success("Zapisano pozycje oferty.")
                except Exception as e:
                    st.error(f"Nie udało się zapisać pozycji: {e}")
            def exp_items_xlsx(dfv):
                out = BytesIO()
                with pd.ExcelWriter(out, engine="openpyxl") as w:
                    dfv.to_excel(w, index=False, sheet_name=f"Pozycje_{qid_items}")
                out.seek(0); return out
            ic2.download_button("📤 Eksport XLSX (pozycje)", data=exp_items_xlsx(ed_i), file_name=f"pozycje_oferta_{qid_items}.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="qi_exp_xlsx_v481")
            upl_i = ic3.file_uploader("📥 Import XLSX/CSV (pozycje)", type=["xlsx","csv"], key="qi_upl_v481")
            if upl_i is not None:
                try:
                    df_new = pd.read_excel(upl_i) if upl_i.name.lower().endswith(".xlsx") else pd.read_csv(upl_i)
                    for col in ["Grupa","Podkategoria","Pozycja","Jm","Ilość","Odpady %","Cena","Brutto?"]:
                        if col not in df_new.columns: df_new[col] = None
                    st.session_state["qi_editor_v481"] = df_new[["Grupa","Podkategoria","Pozycja","Jm","Ilość","Odpady %","Cena","Brutto?"]]
                    st.success("Zaimportowano — podgląd w tabeli, kliknij „Zapisz pozycje”.")
                except Exception as e:
                    st.error(f"Import nieudany: {e}")
        else:
            st.info("Podaj poprawne ID oferty.")

def page_pricing_settings():
    st.subheader("🧾 Ustawienia wycen")
    defs = get_user_defaults(st.session_state["engine"], user["id"])
    c1,c2,c3 = st.columns(3)
    vat = c1.number_input("VAT %", min_value=0.0, step=0.5, value=float(defs["vat_pct"]), key="ps_vat_v481")
    markup = c2.number_input("Narzut %", min_value=0.0, step=0.5, value=float(defs["markup_pct"]), key="ps_markup_v481")
    mode = c3.selectbox("Rodzaj cen", options=["Brutto","Netto"], index=["Brutto","Netto"].index(defs["price_mode"]), key="ps_mode_v481")
    if st.button("💾 Zapisz ustawienia", key="ps_save_v481"):
        set_user_defaults(st.session_state["engine"], user["id"], float(vat), float(markup), mode)
        st.session_state["calc_vat"] = float(vat)
        st.session_state["calc_markup"] = float(markup)
        st.session_state["calc_mode"] = mode
        st.success("Zapisano ustawienia wycen.")

# ---- Global helpers (unchanged aside from idempotency already present) ----
def get_or_create_global_group(engine, name):
    name = (name or "").strip()
    if not name: return None
    with engine.begin() as c:
        row = c.execute(SQLT2("SELECT id FROM groups WHERE user_id IS NULL AND name=:n"), {"n": name}).mappings().first()
        if row: return int(row["id"])
        gid = c.execute(SQLT2("INSERT INTO groups(user_id, name) VALUES (NULL, :n)"), {"n": name}).lastrowid
        return int(gid)

def get_or_create_global_subcat(engine, group_id, name):
    name = (name or "").strip()
    if not name or not group_id: return None
    with engine.begin() as c:
        row = c.execute(SQLT2("""SELECT id FROM subcategories WHERE user_id IS NULL AND group_id=:g AND name=:n"""),
                        {"g": group_id, "n": name}).mappings().first()
        if row: return int(row["id"])
        sid = c.execute(SQLT2("""INSERT INTO subcategories(user_id, group_id, name) VALUES (NULL, :g, :n)"""),
                        {"g": group_id, "n": name}).lastrowid
        return int(sid)

def fetch_global_materials(engine):
    with engine.begin() as c:
        rows = c.execute(SQLT2("""
            SELECT m.id AS ID, g.name AS Grupa, s.name AS Podkategoria,
                   m.name AS Nazwa, m.unit AS Jm, m.price AS Cena, m.price_type AS Rodzaj, m.notes AS Notatki
            FROM materials m
            JOIN groups g ON g.id=m.group_id
            JOIN subcategories s ON s.id=m.subcat_id
            WHERE m.user_id IS NULL AND g.user_id IS NULL AND s.user_id IS NULL
            ORDER BY g.name, s.name, m.name
        """)).mappings().all()
        return pd.DataFrame([dict(r) for r in rows])

def upsert_global_material(engine, row_dict):
    gid = get_or_create_global_group(engine, row_dict.get("Grupa"))
    sid = get_or_create_global_subcat(engine, gid, row_dict.get("Podkategoria"))
    name = (row_dict.get("Nazwa") or "").strip()
    unit = (row_dict.get("Jm") or "szt").strip()
    price = float(row_dict.get("Cena") or 0.0)
    ptype = (row_dict.get("Rodzaj") or "Brutto").strip()
    notes = (row_dict.get("Notatki") or "").strip()
    with engine.begin() as c:
        if row_dict.get("ID"):
            c.execute(SQLT2("""UPDATE materials
                              SET group_id=:g, subcat_id=:s, name=:n, unit=:u, price=:p, price_type=:t, notes=:no
                              WHERE id=:id AND user_id IS NULL"""),
                      {"g":gid,"s":sid,"n":name,"u":unit,"p":price,"t":ptype,"no":notes,"id":int(row_dict["ID"])})
        else:
            c.execute(SQLT2("""INSERT INTO materials(user_id, group_id, subcat_id, name, unit, price, price_type, notes)
                              VALUES (NULL, :g, :s, :n, :u, :p, :t, :no)"""),
                      {"g":gid,"s":sid,"n":name,"u":unit,"p":price,"t":ptype,"no":notes})

def page_users():
    st.subheader("👥 Użytkownicy")
    us = list_users(st.session_state["engine"])
    if not us: st.info("Brak użytkowników.")
    else:
        dfu = pd.DataFrame(us).rename(columns={"id":"ID","email":"E-mail","full_name":"Nazwa","is_admin":"Admin","is_active":"Aktywny","is_verified":"Zweryfikowany","created_at":"Utworzono"})
        st.dataframe(dfu, use_container_width=True, hide_index=True)
    st.markdown("#### ➕ Dodaj użytkownika")
    col = st.columns(3)
    em = col[0].text_input("E-mail", key="adm_new_email_v481")
    nm = col[1].text_input("Nazwa", key="adm_new_name_v481")
    pw = col[2].text_input("Hasło", type="password", key="adm_new_pw_v481")
    c1,c2,c3 = st.columns(3)
    is_admin = c1.checkbox("Admin", key="adm_new_is_admin_v481", value=False)
    is_active = c2.checkbox("Aktywny", key="adm_new_is_active_v481", value=True)
    is_verified = c3.checkbox("Zweryfikowany", key="adm_new_is_verified_v481", value=True)
    if st.button("➕ Dodaj użytkownika", key="adm_add_user_btn_v481"):
        try:
            create_user(st.session_state["engine"], em, pw or secrets.token_hex(6), full_name=nm, is_admin=is_admin, active=is_active, verified=is_verified)
            st.success("Użytkownik dodany."); st.rerun()
        except Exception as e:
            st.error(f"Nie udało się dodać użytkownika: {e}")

    st.markdown("#### ✏️ Edytuj/usuń użytkownika")
    uid = st.number_input("ID użytkownika", min_value=1, step=1, value=1, key="edit_uid_v481")
    ac1,ac2,ac3 = st.columns(3)
    fl_admin = ac1.selectbox("Admin?", options=[True, False], key="edit_is_admin_v481")
    fl_active = ac2.selectbox("Aktywny?", options=[True, False], key="edit_is_active_v481")
    fl_verified = ac3.selectbox("Zweryfikowany?", options=[True, False], key="edit_is_verified_v481")
    bc1,bc2 = st.columns(2)
    if bc1.button("💾 Zapisz flagi", key="save_flags_btn_v481"):
        try:
            if uid == user["id"]: st.warning("Zmiany ról własnego konta mogą Cię wylogować — ostrożnie.")
            set_user_flags(st.session_state["engine"], int(uid), is_admin=fl_admin, is_active=fl_active, is_verified=fl_verified)
            st.success("Zapisano."); st.rerun()
        except Exception as e:
            st.error(f"Błąd zapisu: {e}")
    if bc2.button("🗑️ Usuń użytkownika", key="delete_user_btn_v481"):
        try:
            if int(uid) == int(user["id"]):
                st.error("Nie możesz usunąć własnego konta.")
            else:
                delete_user(st.session_state["engine"], int(uid))
                st.success("Użytkownik usunięty."); st.rerun()
        except Exception as e:
            st.error(f"Nie udało się usunąć: {e}")

def render_smtp_settings():
    st.subheader("📨 SMTP (e-mail)")
    s = cfg["smtp"]
    c1,c2 = st.columns(2)
    s["host"] = c1.text_input("SMTP host", value=s.get("host",""), key="smtp_host_v481")
    s["port"] = c2.number_input("SMTP port", min_value=1, max_value=65535, value=int(s.get("port",587)), key="smtp_port_v481")
    c3,c4 = st.columns(2)
    s["username"] = c3.text_input("SMTP użytkownik", value=s.get("username",""), key="smtp_user_v481")
    s["password"] = c4.text_input("SMTP hasło", value=s.get("password",""), type="password", key="smtp_pass_v481")
    s["sender"] = st.text_input("Adres nadawcy (From)", value=s.get("sender",""), key="smtp_sender_v481")
    b1,b2 = st.columns(2)
    if b1.button("💾 Zapisz SMTP", key="smtp_save_v481"): write_cfg(cfg); st.success("Zapisano ustawienia SMTP.")
    test_to = b2.text_input("Wyślij test na adres", key="smtp_test_to_v481")
    if b2.button("✉️ Wyślij test", key="smtp_test_btn_v481"):
        try:
            ctx = ssl.create_default_context()
            with smtplib.SMTP(s["host"], int(s["port"])) as server:
                server.starttls(context=ctx)
                if s["username"]: server.login(s["username"], s["password"])
                msg = f"From: {s['sender']}\r\nTo: {test_to}\r\nSubject: Test FurnitureCost\r\n\r\nDziała SMTP."
                server.sendmail(s["sender"], [test_to], msg)
            st.success("Test wysłany.")
        except Exception as e:
            st.error(f"Nie udało się wysłać testu: {e}")

def page_system():
    st.subheader("⚙️ System")
    render_db_settings(scope="sys")
    st.markdown("---")
    render_smtp_settings()

# -------- Router --------
if page == "🧮 Kalkulator": page_calculator()
elif page == "📦 Moje materiały": page_my_materials()
elif page == "📁 Oferty": page_quotes()
elif page == "🧾 Ustawienia wycen": page_pricing_settings()
elif page == "🌐 Materiały (globalne/moje)": page_materials_unified()
elif page == "👥 Użytkownicy": page_users()
elif page == "⚙️ System": page_system()
