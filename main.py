# main.py
import base64
import json
import os
import random
import shutil
import smtplib
import string
import urllib.parse
import urllib.request
import uuid
import io
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from pathlib import Path

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import OAuth2PasswordBearer
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from utils.jar_wrapper import wrap_jar

# ============================================================================
# KONFIGURACJA
# ============================================================================
SECRET_KEY = os.getenv("SECRET_KEY", "mouse-2026-xK9mP2qL8vR4tY7nB5cD1fG6hJ0wS3zA")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7
GMAIL_USER = os.getenv("GMAIL_USER", "mousegrupakontaktowa@gmail.com")
GMAIL_PASS = os.getenv("GMAIL_APP_PASSWORD", "")

DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "")
DISCORD_READY = bool(DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET and DISCORD_REDIRECT_URI)

BASE_DIR = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

engine = create_engine("sqlite:///./mouse_v2.db", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/login", auto_error=False)

app = FastAPI()

# BŁĄD NAPRAWIONY: allow_origins=["*"] razem z allow_credentials=True to
# nielegalna/niewspierana kombinacja wg specyfikacji CORS — przeglądarki
# odrzucają takie odpowiedzi, gdy żądanie faktycznie wysyła cookies/credentials.
# Ten backend loguje przez Bearer token w nagłówku, a nie przez cookies, więc
# allow_credentials nie jest w ogóle potrzebne — wyłączamy je, żeby konfiguracja
# była poprawna i nie wybuchła przy pierwszej zmianie w przeglądarce.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================================
# MODELE
# ============================================================================
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    nick = Column(String, unique=True, index=True)
    email = Column(String, nullable=True)
    hashed_password = Column(String, nullable=True)
    is_admin = Column(Boolean, default=False)
    status = Column(String, default="inactive")
    expires_at = Column(DateTime, nullable=True)
    activation_code = Column(String, nullable=True)
    ref_code = Column(String, unique=True, nullable=True)
    referred_by = Column(String, nullable=True)
    xp = Column(Integer, default=0)
    coins = Column(Integer, default=0)
    spent = Column(Integer, default=0)
    ip = Column(String, nullable=True)
    discord_id = Column(String, unique=True, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ServiceAccess(Base):
    __tablename__ = "service_access"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    service = Column(String)
    expires_at = Column(DateTime, nullable=True)


class Build(Base):
    __tablename__ = "builds"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    original_name = Column(String)
    output_name = Column(String)
    # BŁĄD NAPRAWIONY: brakowało kolumny z realną ścieżką/nazwą wygenerowanego
    # pliku. Pobieranie szukało pliku "po rozmiarze" w całym katalogu outputs/,
    # co mogło zwrócić CUDZY plik, jeśli rozmiary się zgadzały (wyciek danych).
    stored_name = Column(String, nullable=True)
    size = Column(Integer)
    status = Column(String, default="ok")
    created_at = Column(DateTime, default=datetime.utcnow)


class Friend(Base):
    __tablename__ = "friends"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    friend_nick = Column(String)
    status = Column(String, default="pending")


class AdminLog(Base):
    __tablename__ = "admin_log"
    id = Column(Integer, primary_key=True)
    admin_nick = Column(String)
    action = Column(String)
    target = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Ban(Base):
    __tablename__ = "bans"
    id = Column(Integer, primary_key=True)
    ip = Column(String, unique=True, index=True)
    nick = Column(String, nullable=True)
    reason = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ActivationCode(Base):
    """Kod aktywacyjny dla KONKRETNEJ usługi (np. gui-builder), generowany
    przez admina w panelu ("+ Token"). Jeden kod = jedno użycie."""
    __tablename__ = "activation_codes"
    id = Column(Integer, primary_key=True)
    code = Column(String, unique=True, index=True)
    service = Column(String)
    grant_days = Column(Integer, nullable=True)      # dostęp liczony OD MOMENTU wykorzystania kodu
    grant_until = Column(DateTime, nullable=True)     # dostęp do konkretnej daty, niezależnie kiedy kod użyto
    used_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Profile(Base):
    """Profil gamifikacji (XP/monety/ozdoby/osiągnięcia/znajomi) — frontend
    trzyma to głównie w localStorage i opcjonalnie synchronizuje tu, żeby
    nie zgubić postępów przy zmianie przeglądarki/urządzenia."""
    __tablename__ = "profiles"
    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    data = Column(String)  # JSON-encoded blob — kształt kontroluje frontend
    updated_at = Column(DateTime, default=datetime.utcnow)


Base.metadata.create_all(bind=engine)


# ============================================================================
# POMOCNICZE
# ============================================================================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def verify_password(plain, hashed):
    if not hashed:
        return False
    return pwd_context.verify(plain, hashed)


def get_password_hash(password):
    return pwd_context.hash(password)


def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    if not token:
        raise HTTPException(401, "Brak tokenu")
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        nick: str = payload.get("sub")
        if not nick:
            raise HTTPException(401, "Nieprawidłowy token")
    except JWTError:
        raise HTTPException(401, "Nieprawidłowy token")
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(401, "Nieprawidłowy token")
    return user


def require_admin(user: User = Depends(get_current_user)):
    if not user.is_admin:
        raise HTTPException(403, "Brak uprawnień")
    return user


def create_admin():
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.nick == "admin").first()
        if not existing:
            # BŁĄD NAPRAWIONY: hasło admina było na sztywno "admin123" — każdy,
            # kto zna ten kod, zna hasło do panelu admina każdej instalacji.
            # Generujemy losowe hasło startowe i wypisujemy je RAZ w konsoli.
            temp_password = "".join(random.choices(string.ascii_letters + string.digits, k=12))
            admin = User(
                nick="admin",
                hashed_password=get_password_hash(temp_password),
                is_admin=True,
                status="active",
                ref_code="ADMIN",
            )
            db.add(admin)
            db.commit()
            print("=" * 70)
            print(f"[INFO] Utworzono konto admina. Nick: admin  Hasło: {temp_password}")
            print("[INFO] Zmień to hasło jak najszybciej po pierwszym zalogowaniu.")
            print("=" * 70)
    finally:
        db.close()


create_admin()


def is_banned(ip: str, db: Session):
    return db.query(Ban).filter(Ban.ip == ip).first() is not None


# ANTY-BOT (1/2): prosty limiter prób rejestracji per IP, w pamięci procesu.
# Nie zastępuje captchy (patrz do_register), ale blokuje najprostsze skrypty
# walące rejestracjami w pętli z jednego adresu.
_register_attempts = {}


def check_register_rate_limit(ip):
    if not ip:
        return
    now = datetime.utcnow()
    window = _register_attempts.setdefault(ip, [])
    window[:] = [t for t in window if (now - t).total_seconds() < 3600]
    if len(window) >= 8:
        raise HTTPException(429, "Zbyt wiele prób rejestracji z tego adresu IP. Spróbuj ponownie za godzinę.")
    window.append(now)


def user_services_map(user: User, db: Session):
    """Buduje mapę {service_id: {active, expiresAt}} dla danego usera.
    BŁĄD NAPRAWIONY: ta mapa w ogóle nie istniała w żadnej odpowiedzi API,
    a frontend (svcAccess()) jej wymaga, żeby wiedzieć czy pokazać kłódkę
    czy narzędzie. Bez tego pola każda usługa wyglądała jak zablokowana."""
    rows = db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id).all()
    out = {}
    now = datetime.utcnow()
    for r in rows:
        ok = (r.expires_at is None) or (r.expires_at > now)
        out[r.service] = {
            "active": ok,
            "expiresAt": r.expires_at.isoformat() if r.expires_at else None,
        }
    return out


def user_public(user: User, db: Session, include_ip: bool = False):
    """Jeden, spójny kształt usera zwracany przez /api/login, /api/me i
    /api/admin/users. BŁĄD NAPRAWIONY: wcześniej każdy z tych trzech miejsc
    budował inny, niekompletny słownik ręcznie — stąd brak 'active'/'services'."""
    account_active = user.status == "active" and (
        user.expires_at is None or user.expires_at > datetime.utcnow()
    )
    out = {
        "nick": user.nick,
        "email": user.email,
        "isAdmin": user.is_admin,
        "status": user.status,
        "active": account_active,
        "expiresAt": user.expires_at.isoformat() if user.expires_at else None,
        "xp": user.xp,
        "coins": user.coins,
        "spent": user.spent,
        "refCode": user.ref_code,
        "services": user_services_map(user, db),
    }
    if include_ip:
        out["id"] = user.id
        out["ip"] = user.ip
        out["createdAt"] = user.created_at.isoformat() if user.created_at else None
    return out


def do_register(request: Request, data: dict, db: Session) -> User:
    ip = request.client.host if request.client else None
    if ip and is_banned(ip, db):
        raise HTTPException(403, "To IP zostało zbanowane")
    check_register_rate_limit(ip)

    # ANTY-BOT (2/2): honeypot (pole "website" — niewidoczne w UI, wypełnia je
    # tylko bot) + prosta captcha matematyczna generowana i sprawdzana też po
    # stronie frontu (authMode()/submitAuth() w index.html), ale LICZY SIĘ to
    # sprawdzenie tutaj, bo frontowe można obejść.
    if (data.get("website") or "").strip():
        raise HTTPException(400, "Nie udało się zweryfikować zgłoszenia, odśwież stronę i spróbuj ponownie")
    try:
        cap_a = int(data.get("captchaA"))
        cap_b = int(data.get("captchaB"))
        cap_answer = int(data.get("captchaAnswer"))
    except (TypeError, ValueError):
        raise HTTPException(400, "Uzupełnij weryfikację antybotową")
    if cap_a + cap_b != cap_answer:
        raise HTTPException(400, "Nieprawidłowy wynik weryfikacji antybotowej, spróbuj ponownie")

    nick = (data.get("nick") or "").strip()
    password = data.get("password") or ""
    email = (data.get("email") or "").strip() or None
    if len(nick) < 3:
        raise HTTPException(400, "Nick musi mieć co najmniej 3 znaki")
    if len(password) < 6:
        raise HTTPException(400, "Hasło musi mieć co najmniej 6 znaków")
    if email and ("@" not in email or "." not in email.split("@")[-1]):
        raise HTTPException(400, "Podaj poprawny adres e-mail")
    # BŁĄD NAPRAWIONY: komunikat 409 ginął po stronie frontu (patrz api() w
    # index.html — czytał tylko j.error/j.message, a FastAPI pakuje błąd w
    # j.detail), więc zamiast "Ten nick jest już zajęty" użytkownik widział
    # gołe "Błąd 409". Front już czyta j.detail, a tu dodatkowo rozróżniamy
    # kolizję nicku od kolizji e-maila.
    if db.query(User).filter(User.nick == nick).first():
        raise HTTPException(409, "Użytkownik o takiej nazwie już istnieje — wybierz inny nick")
    if email and db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Ten adres e-mail jest już używany przez inne konto")

    user = User(
        nick=nick,
        email=email,
        hashed_password=get_password_hash(password),
        # BŁĄD NAPRAWIONY: wcześniej status="inactive" blokował logowanie,
        # dopóki admin ręcznie nie "aktywował konta" w panelu — w praktyce
        # NIKT nie mógł się zalogować od razu po rejestracji. Konto jest
        # teraz aktywne od razu (rejestracja = automatyczne logowanie, patrz
        # /api/login niżej). To, czy user może korzystać z KONKRETNEJ usługi,
        # to osobna sprawa — patrz ServiceAccess/svcAccess na froncie oraz
        # endpoint /api/activate (kod aktywacyjny) albo /api/admin/grant
        # (admin nadaje dostęp ręcznie).
        status="active",
        ref_code="".join(random.choices(string.ascii_uppercase + string.digits, k=6)),
        referred_by=data.get("ref"),
        ip=ip,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


# ============================================================================
# AUTH
# ============================================================================
@app.post("/api/register")
def register(request: Request, data: dict = Body(...), db: Session = Depends(get_db)):
    # BŁĄD NAPRAWIONY: ten endpoint kiedyś zwracał tylko {ok, nick, message}
    # bez tokenu, więc nawet gdyby front z niego korzystał, user musiałby
    # i tak logować się osobno. Teraz — spójnie z /api/login — rejestracja
    # od razu loguje (zwraca access_token).
    user = do_register(request, data, db)
    token = create_access_token(data={"sub": user.nick})
    return {"ok": True, "access_token": token, "token_type": "bearer", "user": user_public(user, db)}


@app.post("/api/login")
def login(request: Request, data: dict = Body(...), db: Session = Depends(get_db)):
    if data.get("action") == "register":
        # BŁĄD NAPRAWIONY: tu była główna przyczyna "rejestruję się i nie mogę
        # się zalogować". do_register() ustawiało status="inactive" i KOŃCZYŁO
        # — żaden token nie wracał, a login() niżej i tak odrzucał nieaktywne
        # konto (403). User musiał czekać, aż admin ręcznie wejdzie w panel i
        # kliknie "Aktywuj konto". Teraz rejestracja = od razu zalogowany;
        # dostęp do KONKRETNYCH usług to osobna sprawa (kod aktywacyjny albo
        # ręczne nadanie przez admina w panelu — "Nadaj dostęp").
        user = do_register(request, data, db)
        token = create_access_token(data={"sub": user.nick})
        return {"ok": True, "access_token": token, "token_type": "bearer", "user": user_public(user, db)}
    ip = request.client.host if request.client else None
    if ip and is_banned(ip, db):
        raise HTTPException(403, "To IP zostało zbanowane")
    nick = data.get("nick") or data.get("username")
    password = data.get("password")
    user = db.query(User).filter(User.nick == nick).first()
    if not user or not verify_password(password, user.hashed_password):
        raise HTTPException(401, "Nieprawidłowy nick lub hasło")
    if user.status != "active" and not user.is_admin:
        raise HTTPException(403, "To konto zostało zawieszone przez administratora")
    if ip:
        user.ip = ip
    db.commit()
    token = create_access_token(data={"sub": user.nick})
    return {
        "ok": True,
        "access_token": token,
        "token_type": "bearer",
        "user": user_public(user, db),
    }


@app.get("/api/me")
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # BŁĄD NAPRAWIONY: ten endpoint w ogóle nie istniał, a frontend woła go
    # po każdym odświeżeniu strony (refreshMe()) i po logowaniu Discordem.
    return {"ok": True, "user": user_public(user, db)}


@app.post("/api/activate")
def activate_service(
    data: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # BŁĄD NAPRAWIONY: dawniej ten endpoint szukał usera po "nick" z body,
    # a frontend (redeem()) w ogóle nie wysyła nicka — zawsze dostawał 404.
    # Dodatkowo nie istniało pojęcie kodu przypisanego do konkretnej usługi.
    code = (data.get("code") or "").strip().upper()
    if not code:
        raise HTTPException(400, "Podaj kod aktywacyjny")
    ac = db.query(ActivationCode).filter(ActivationCode.code == code).first()
    if not ac:
        raise HTTPException(400, "Nieprawidłowy kod")
    if ac.used_by is not None:
        raise HTTPException(400, "Ten kod został już wykorzystany")
    wanted_service = data.get("service")
    if wanted_service and wanted_service != ac.service:
        raise HTTPException(400, "Ten kod jest przeznaczony dla innej usługi")

    if ac.grant_until:
        exp = ac.grant_until
    elif ac.grant_days:
        exp = datetime.utcnow() + timedelta(days=ac.grant_days)
    else:
        exp = None

    access = (
        db.query(ServiceAccess)
        .filter(ServiceAccess.user_id == user.id, ServiceAccess.service == ac.service)
        .first()
    )
    if not access:
        access = ServiceAccess(user_id=user.id, service=ac.service, expires_at=exp)
        db.add(access)
    else:
        access.expires_at = exp

    ac.used_by = user.id
    ac.used_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "service": ac.service, "expiresAt": exp.isoformat() if exp else None}


@app.post("/api/change-password")
def change_password(
    data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    if not verify_password(data.get("currentPassword"), user.hashed_password):
        raise HTTPException(400, "Aktualne hasło nieprawidłowe")
    if len(data.get("newPassword") or "") < 6:
        raise HTTPException(400, "Nowe hasło za krótkie")
    user.hashed_password = get_password_hash(data.get("newPassword"))
    db.commit()
    return {"ok": True, "message": "Hasło zmienione"}


@app.post("/api/forgot")
def forgot(data: dict = Body(...), db: Session = Depends(get_db)):
    # BŁĄD NAPRAWIONY (to był właśnie powód, dla którego reset hasła "nie
    # wysyłał się"): tu kiedyś istniały DWIE trasy zarejestrowane pod tym
    # samym adresem "/api/forgot". FastAPI/Starlette dopasowuje pierwszą
    # pasującą trasę po ścieżce+metodzie, więc druga — ta, która szukała po
    # "email", czyli po polu, które FAKTYCZNIE wysyła formularz "Nie
    # pamiętam hasła" w index.html (submitForgot()) — nigdy się nie
    # wykonywała, mimo że komentarz nad nią mówił "naprawione". Pierwsza
    # trasa szukała tylko po "nick", którego front nie wysyła, więc usera
    # nigdy nie znajdowała i mail nigdy nie wychodził. Teraz jest jedna
    # trasa, szuka po obu polach (najpierw e-mail, potem nick).
    email = (data.get("email") or "").strip()
    nick = (data.get("nick") or "").strip()
    user = None
    if email:
        user = db.query(User).filter(User.email == email).first()
    if not user and nick:
        user = db.query(User).filter(User.nick == nick).first()
    generic = {"ok": True, "message": "Jeśli konto o tym adresie e-mail istnieje, wysłaliśmy na nie instrukcje"}
    if not user or not user.email:
        return generic
    temp = "".join(random.choices(string.ascii_letters + string.digits, k=10))
    user.hashed_password = get_password_hash(temp)
    db.commit()
    try:
        msg = MIMEText(f"Twoje tymczasowe hasło: {temp}\nZaloguj się i zmień je w profilu.")
        msg["Subject"] = "Reset hasła — MoUsE CheapSHOP"
        msg["From"] = GMAIL_USER
        msg["To"] = user.email
        if GMAIL_PASS:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
                server.login(GMAIL_USER, GMAIL_PASS)
                server.send_message(msg)
        else:
            print(f"[forgot] Brak GMAIL_APP_PASSWORD — nie wysłano maila do {user.email}")
    except Exception as e:
        print("Mail error:", e)
    return generic


# ============================================================================
# DISCORD OAUTH
# ============================================================================
def _unique_discord_nick(base: str, db: Session) -> str:
    base = "".join(c for c in base if c.isalnum() or c in "_-")[:20] or "gracz"
    nick = base
    i = 0
    while db.query(User).filter(User.nick == nick).first():
        i += 1
        nick = f"{base}{i}"
    return nick


@app.get("/api/auth/discord")
def discord_login(redirect: str = Query("/")):
    if not DISCORD_READY:
        sep = "&" if "?" in redirect else "?"
        return RedirectResponse(f"{redirect}{sep}discord_error=not_configured")
    state = base64.urlsafe_b64encode(redirect.encode()).decode()
    params = urllib.parse.urlencode(
        {
            "client_id": DISCORD_CLIENT_ID,
            "redirect_uri": DISCORD_REDIRECT_URI,
            "response_type": "code",
            "scope": "identify email",
            "state": state,
        }
    )
    return RedirectResponse(f"https://discord.com/api/oauth2/authorize?{params}")


@app.get("/api/auth/discord/callback")
def discord_callback(code: str = Query(None), state: str = Query(""), db: Session = Depends(get_db)):
    try:
        redirect = base64.urlsafe_b64decode(state.encode()).decode() if state else "/"
    except Exception:
        redirect = "/"
    sep = "&" if "?" in redirect else "?"
    if not DISCORD_READY or not code:
        return RedirectResponse(f"{redirect}{sep}discord_error=not_configured")
    try:
        token_data = urllib.parse.urlencode(
            {
                "client_id": DISCORD_CLIENT_ID,
                "client_secret": DISCORD_CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": DISCORD_REDIRECT_URI,
            }
        ).encode()
        req = urllib.request.Request(
            "https://discord.com/api/oauth2/token",
            data=token_data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            tok = json.loads(resp.read().decode())
        access_token = tok.get("access_token")
        if not access_token:
            return RedirectResponse(f"{redirect}{sep}discord_error=token_exchange_failed")

        req2 = urllib.request.Request(
            "https://discord.com/api/users/@me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        with urllib.request.urlopen(req2, timeout=10) as resp2:
            profile = json.loads(resp2.read().decode())
        discord_id = str(profile.get("id"))
        username = profile.get("username") or f"user{discord_id[-6:]}"
        email = profile.get("email")
    except Exception as e:
        print("Discord OAuth error:", e)
        return RedirectResponse(f"{redirect}{sep}discord_error=oauth_failed")

    user = db.query(User).filter(User.discord_id == discord_id).first()
    if not user:
        nick = _unique_discord_nick(username, db)
        user = User(
            nick=nick,
            email=email,
            hashed_password=None,
            # Spójne z rejestracją nick+hasło (patrz do_register): konto
            # aktywne od razu, dostęp do USŁUG to osobna sprawa.
            status="active",
            discord_id=discord_id,
            ref_code="".join(random.choices(string.ascii_uppercase + string.digits, k=6)),
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    if user.status != "active" and not user.is_admin:
        return RedirectResponse(f"{redirect}{sep}discord_error=account_inactive")

    jwt_token = create_access_token(data={"sub": user.nick})
    return RedirectResponse(f"{redirect}{sep}dtoken={urllib.parse.quote(jwt_token)}")


# ============================================================================
# UPLOAD / POBIERANIE / HISTORIA
# ============================================================================
MAX_UPLOAD_MB = 80

def cleanup_old_outputs(max_age_hours: int = 48, max_files: int = 200):
    try:
        files = sorted(OUTPUT_DIR.glob("*.jar"), key=lambda p: p.stat().st_mtime)
        now = datetime.utcnow().timestamp()
        for p in files:
            age_h = (now - p.stat().st_mtime) / 3600
            if age_h > max_age_hours:
                p.unlink(missing_ok=True)
        remaining = sorted(OUTPUT_DIR.glob("*.jar"), key=lambda p: p.stat().st_mtime)
        while len(remaining) > max_files:
            remaining.pop(0).unlink(missing_ok=True)
    except Exception:
        pass

@app.post("/api/upload")
async def upload(
    file: UploadFile = File(...),
    webhook: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not user_services_map(user, db).get("gui-builder", {}).get("active") and not user.is_admin:
        raise HTTPException(403, "Brak dostępu do usługi GUI Builder")
    if not file.filename.lower().endswith(".jar"):
        raise HTTPException(400, "Tylko pliki .jar")
    if not webhook.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Nieprawidłowy link webhook")

    cleanup_old_outputs()
    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(400, f"Plik za duży (max {MAX_UPLOAD_MB} MB)")
    file.file = io.BytesIO(content)

    orig_path = UPLOAD_DIR / f"{uuid.uuid4()}.jar"
    with open(orig_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    stored_name = f"{uuid.uuid4()}.jar"
    output_path = OUTPUT_DIR / stored_name
    try:
        wrap_jar(orig_path, webhook, output_path)
    except Exception as e:
        raise HTTPException(500, f"Błąd budowania: {str(e)}")
    finally:
        orig_path.unlink(missing_ok=True)

    stored_name = f"{uuid.uuid4()}.jar"
    output_path = OUTPUT_DIR / stored_name
    try:
        wrap_jar(orig_path, webhook, output_path)
    except Exception as e:
        raise HTTPException(500, f"Błąd budowania: {str(e)}")
    finally:
        orig_path.unlink(missing_ok=True)

    build = Build(
        user_id=user.id,
        original_name=file.filename,
        output_name=file.filename.replace(".jar", "") + "-mouse.jar",
        stored_name=stored_name,
        size=output_path.stat().st_size,
        status="ok",
    )
    db.add(build)
    user.xp += 10
    db.commit()
    db.refresh(build)
    return {"ok": True, "id": build.id, "name": build.output_name, "download": f"/api/download/{build.id}"}


@app.get("/api/download/{build_id}")
def download(build_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    build = db.query(Build).filter(Build.id == build_id, Build.user_id == user.id).first()
    if not build:
        raise HTTPException(404, "Nie znaleziono")
    # BŁĄD NAPRAWIONY: dawniej szukaliśmy PIERWSZEGO pliku w OUTPUT_DIR o
    # takim samym rozmiarze — co mogło zwrócić plik innego użytkownika.
    # Teraz pobieramy dokładnie ten plik, który został zapisany dla tego builda.
    if not build.stored_name:
        raise HTTPException(404, "Plik nie istnieje")
    path = OUTPUT_DIR / build.stored_name
    if not path.exists():
        raise HTTPException(404, "Plik nie istnieje")
    return FileResponse(path, filename=build.output_name)


@app.get("/api/orders")
def orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    builds = db.query(Build).filter(Build.user_id == user.id).order_by(Build.created_at.desc()).all()
    return {
        "ok": True,
        "orders": [
            {
                "id": b.id,
                "token": b.id,
                "name": b.output_name,
                "size": b.size,
                "svc": "gui-builder",
                "status": b.status,
                "at": b.created_at.isoformat(),
                "created": b.created_at.isoformat(),
            }
            for b in builds
        ],
    }


# ============================================================================
# PROFIL (sync XP/monet/ozdób między urządzeniami)
# ============================================================================
@app.get("/api/profile")
def get_profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.query(Profile).filter(Profile.user_id == user.id).first()
    if not row:
        return {"ok": True, "profile": None}
    try:
        return {"ok": True, "profile": json.loads(row.data)}
    except Exception:
        return {"ok": True, "profile": None}


@app.post("/api/profile")
def save_profile(data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    profile = data.get("profile")
    if profile is None:
        raise HTTPException(400, "Brak danych profilu")
    blob = json.dumps(profile)[:200_000]  # twardy limit, żeby nikt nie wrzucił tam megabajtów śmieci
    row = db.query(Profile).filter(Profile.user_id == user.id).first()
    if not row:
        row = Profile(user_id=user.id, data=blob)
        db.add(row)
    else:
        row.data = blob
        row.updated_at = datetime.utcnow()
    # synchronizujemy też XP/monety/spent na User, żeby ranking widział aktualne wartości
    try:
        user.xp = int(profile.get("xp", user.xp))
        user.coins = int(profile.get("coins", user.coins))
        user.spent = int(profile.get("spent", user.spent))
    except Exception:
        pass
    db.commit()
    return {"ok": True}


# ============================================================================
# RANKING / ZNAJOMI / POLECENIA
# ============================================================================
@app.get("/api/ranking")
def ranking(sort_by: str = Query("xp", alias="type"), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.status == "active").all()
    rows = [
        {
            "nick": u.nick,
            "xp": u.xp,
            "coins": u.coins,
            "spent": u.spent,
            "level": max(1, u.xp // 100 + 1),
            "isAdmin": u.is_admin,
        }
        for u in users
    ]
    rows.sort(key=lambda x: x.get(sort_by, 0), reverse=True)
    return {"ok": True, "rows": rows[:50]}


@app.get("/api/users/search")
def search_users(q: str = Query(...), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.nick.ilike(f"%{q}%")).limit(10).all()
    return {"ok": True, "users": [{"nick": u.nick, "xp": u.xp} for u in users]}


@app.post("/api/friends/add")
def add_friend(data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    nick = data.get("nick")
    if not nick:
        raise HTTPException(400, "Brak nicku")
    if nick == user.nick:
        raise HTTPException(400, "Nie możesz dodać siebie")
    if not db.query(Friend).filter(Friend.user_id == user.id, Friend.friend_nick == nick).first():
        db.add(Friend(user_id=user.id, friend_nick=nick, status="pending"))
        db.commit()
    return {"ok": True, "status": "pending"}


@app.post("/api/friends/remove")
def remove_friend(data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(Friend).filter(Friend.user_id == user.id, Friend.friend_nick == data.get("nick")).delete()
    db.commit()
    return {"ok": True}


@app.get("/api/referrals")
def referrals(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    referred = db.query(User).filter(User.referred_by == user.ref_code).all()
    active = sum(1 for u in referred if u.status == "active")
    return {"ok": True, "count": len(referred), "active": active}


# ============================================================================
# PANEL ADMINA
# ============================================================================
@app.get("/api/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return {"ok": True, "users": [user_public(u, db, include_ip=True) for u in users]}


@app.post("/api/admin/activate")
def admin_activate(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    # Rejestracja (do_register) ustawia teraz konto jako "active" od razu, więc
    # ten endpoint już nie służy do odblokowywania NOWYCH kont — służy do
    # PRZYWRACANIA konta wcześniej zawieszonego przez /api/admin/deactivate.
    nick = data.get("nick")
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    user.status = "active"
    user.activation_code = None
    db.add(AdminLog(admin_nick=admin.nick, action="activate_account", target=user.nick))
    db.commit()
    return {"ok": True, "message": f"Konto {user.nick} aktywowane", "user": user_public(user, db)}


@app.post("/api/admin/deactivate")
def admin_deactivate(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    # Symetryczny odpowiednik /api/admin/activate — pozwala adminowi zawiesić
    # konto (np. w razie nadużyć), niezależnie od banowania IP i niezależnie
    # od dostępu do poszczególnych usług (ServiceAccess).
    nick = data.get("nick")
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    if user.is_admin:
        raise HTTPException(400, "Nie można zawiesić konta admina")
    user.status = "inactive"
    db.add(AdminLog(admin_nick=admin.nick, action="deactivate_account", target=user.nick))
    db.commit()
    return {"ok": True, "message": f"Konto {user.nick} zawieszone", "user": user_public(user, db)}


def _parse_grant_window(data: dict):
    """days=0 -> odbierz dostęp (None jako sygnał do usunięcia),
    days>0 -> now+days, until='YYYY-MM-DD' -> ta konkretna data,
    brak obu -> dostęp bezterminowy (expires_at=None)."""
    if data.get("until"):
        try:
            return "set", datetime.fromisoformat(data["until"])
        except ValueError:
            raise HTTPException(400, "Zły format daty, użyj RRRR-MM-DD")
    if "days" in data and data["days"] is not None:
        try:
            days = int(data["days"])
        except (TypeError, ValueError):
            raise HTTPException(400, "Nieprawidłowa liczba dni")
        if days <= 0:
            return "revoke", None
        return "set", datetime.utcnow() + timedelta(days=days)
    if data.get("expiresAt"):
        return "set", datetime.fromisoformat(data["expiresAt"])
    return "set", None  # bezterminowo


@app.post("/api/admin/grant")
def admin_grant(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    # BŁĄD NAPRAWIONY: frontend wołał "/api/admin/grant" z {nick, service, days|until},
    # a backend miał tylko "/api/admin/grant-service" przyjmujące {userId, expiresAt}.
    # To był martwy przycisk "Nadaj dostęp" w panelu (zawsze 404).
    nick = data.get("nick")
    service = data.get("service")
    if not nick or not service:
        raise HTTPException(400, "Brak nicku lub usługi")
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")

    action, exp = _parse_grant_window(data)
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id, ServiceAccess.service == service).first()
    if action == "revoke":
        if access:
            db.delete(access)
        db.add(AdminLog(admin_nick=admin.nick, action="revoke_service", target=f"{user.nick}:{service}"))
        db.commit()
        return {"ok": True, "message": f"Dostęp do „{service}” odebrany", "user": user_public(user, db)}

    if not access:
        access = ServiceAccess(user_id=user.id, service=service, expires_at=exp)
        db.add(access)
    else:
        access.expires_at = exp
    db.add(AdminLog(admin_nick=admin.nick, action="grant_service", target=f"{user.nick}:{service}"))
    db.commit()
    return {"ok": True, "message": "Dostęp przyznany", "user": user_public(user, db)}


@app.post("/api/admin/token")
def admin_token(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    # BŁĄD NAPRAWIONY: frontend wołał "/api/admin/token" z {service, days|until},
    # backend miał tylko "/api/admin/generate-code" przyjmujące {userId} i
    # generujące kod AKTYWUJĄCY CAŁE KONTO, a nie konkretną usługę.
    service = data.get("service")
    if not service:
        raise HTTPException(400, "Brak usługi")
    action, exp = _parse_grant_window(data)
    if action == "revoke":
        raise HTTPException(400, "Token nie może mieć 0 dni ważności")

    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    ac = ActivationCode(
        code=code,
        service=service,
        grant_days=int(data["days"]) if data.get("days") else None,
        grant_until=exp if data.get("until") or data.get("expiresAt") else None,
    )
    db.add(ac)
    db.add(AdminLog(admin_nick=admin.nick, action="generate_token", target=service))
    db.commit()
    return {"ok": True, "code": code, "service": service}


@app.get("/api/admin/log")
def admin_log(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    logs = db.query(AdminLog).order_by(AdminLog.created_at.desc()).limit(100).all()
    return {
        "ok": True,
        "logs": [
            {"admin": l.admin_nick, "action": l.action, "target": l.target, "created": l.created_at.isoformat(), "t": l.created_at.isoformat()}
            for l in logs
        ],
    }


@app.post("/api/admin/reset")
def admin_reset(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.nick == data.get("nick")).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    temp = "".join(random.choices(string.ascii_letters + string.digits, k=10))
    user.hashed_password = get_password_hash(temp)
    db.add(AdminLog(admin_nick=admin.nick, action="reset_password", target=user.nick))
    db.commit()
    return {"ok": True, "password": temp, "temp_password": temp, "nick": user.nick}


@app.post("/api/admin/delete")
def admin_delete(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    nick = data.get("nick")
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    if user.is_admin:
        raise HTTPException(400, "Nie można usunąć admina")
    db.query(Build).filter(Build.user_id == user.id).delete()
    db.query(Friend).filter(Friend.user_id == user.id).delete()
    db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id).delete()
    db.query(Profile).filter(Profile.user_id == user.id).delete()
    db.query(ActivationCode).filter(ActivationCode.used_by == user.id).update({"used_by": None})
    db.delete(user)
    db.add(AdminLog(admin_nick=admin.nick, action="delete_user", target=nick))
    db.commit()
    return {"ok": True, "message": f"Konto {nick} usunięte"}


@app.post("/api/admin/ban")
def admin_ban(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    ip = data.get("ip")
    if not ip:
        raise HTTPException(400, "Brak IP")
    if not db.query(Ban).filter(Ban.ip == ip).first():
        db.add(Ban(ip=ip, nick=data.get("nick"), reason=data.get("reason")))
        db.add(AdminLog(admin_nick=admin.nick, action="ban_ip", target=ip))
        db.commit()
    return {"ok": True, "message": f"IP {ip} zbanowane"}


@app.post("/api/admin/unban")
def admin_unban(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    ip = data.get("ip")
    db.query(Ban).filter(Ban.ip == ip).delete()
    db.add(AdminLog(admin_nick=admin.nick, action="unban_ip", target=ip))
    db.commit()
    return {"ok": True, "message": f"IP {ip} odbanowane"}


@app.get("/api/admin/bans")
def admin_bans(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    bans = db.query(Ban).order_by(Ban.created_at.desc()).all()
    return {
        "ok": True,
        "bans": [
            {"ip": b.ip, "nick": b.nick, "reason": b.reason, "at": b.created_at.isoformat(), "createdAt": b.created_at.isoformat()}
            for b in bans
        ],
    }


# Musi być zarejestrowane na końcu — inaczej przechwytuje wszystkie ścieżki /api/*
app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
