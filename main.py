# main.py
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Query, Body, Request
from fastapi.security import OAuth2PasswordBearer
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, DateTime, Boolean, ForeignKey
from sqlalchemy.orm import sessionmaker, declarative_base, Session
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from pathlib import Path
import shutil, uuid, os, random, string, smtplib
from email.mime.text import MIMEText

from utils.jar_wrapper import wrap_jar

SECRET_KEY = os.getenv("SECRET_KEY", "mouse-super-secret-key-zmien-to-pozniej")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7
GMAIL_USER = "mousegrupakontaktowa@gmail.com"
GMAIL_PASS = os.getenv("GMAIL_APP_PASSWORD", "")

BASE_DIR = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

engine = create_engine("sqlite:///./mouse_v2.db", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/login")

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    nick = Column(String, unique=True, index=True)
    email = Column(String, nullable=True)
    hashed_password = Column(String)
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
    size = Column(Integer)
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

Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def verify_password(plain, hashed):
    return pwd_context.verify(plain, hashed)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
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
    if not db.query(User).filter(User.nick == "admin").first():
        admin = User(nick="admin", hashed_password=get_password_hash("admin123"), is_admin=True, status="active", ref_code="ADMIN")
        db.add(admin)
        db.commit()
    db.close()

create_admin()

def is_banned(ip: str, db: Session):
    return db.query(Ban).filter(Ban.ip == ip).first() is not None

def do_register(request: Request, data: dict, db: Session):
    ip = request.client.host
    if is_banned(ip, db):
        raise HTTPException(403, "IP zbanowane")
    nick = (data.get("nick") or "").strip()
    password = data.get("password") or ""
    if len(nick) < 3:
        raise HTTPException(400, "Nick musi mieć co najmniej 3 znaki")
    if len(password) < 6:
        raise HTTPException(400, "Hasło musi mieć co najmniej 6 znaków")
    if db.query(User).filter(User.nick == nick).first():
        raise HTTPException(409, "Ten nick jest już zajęty")
    user = User(nick=nick, email=data.get("email"), hashed_password=get_password_hash(password), status="inactive",
                ref_code="".join(random.choices(string.ascii_uppercase + string.digits, k=6)), referred_by=data.get("ref"), ip=ip)
    db.add(user)
    db.commit()
    return {"ok": True, "nick": nick, "message": "Konto utworzone, oczekuje na aktywację"}

@app.post("/api/register")
def register(request: Request, data: dict = Body(...), db: Session = Depends(get_db)):
    return do_register(request, data, db)

@app.post("/api/login")
def login(request: Request, data: dict = Body(...), db: Session = Depends(get_db)):
    if data.get("action") == "register":
        return do_register(request, data, db)
    ip = request.client.host
    if is_banned(ip, db):
        raise HTTPException(403, "IP zbanowane")
    nick = data.get("nick") or data.get("username")
    password = data.get("password")
    user = db.query(User).filter(User.nick == nick).first()
    if not user or not verify_password(password, user.hashed_password):
        raise HTTPException(401, "Nieprawidłowy nick lub hasło")
    if user.status != "active":
        raise HTTPException(403, "Konto nie jest aktywne")
    user.ip = ip
    db.commit()
    token = create_access_token(data={"sub": user.nick})
    return {"ok": True, "access_token": token, "token_type": "bearer",
            "user": {"nick": user.nick, "isAdmin": user.is_admin, "status": user.status,
                     "expiresAt": user.expires_at.isoformat() if user.expires_at else None,
                     "xp": user.xp, "coins": user.coins, "spent": user.spent}}

@app.post("/api/activate")
def activate(data: dict = Body(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.nick == data.get("nick")).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    if user.status == "active":
        return {"ok": True, "message": "Konto już aktywne"}
    if not user.activation_code or user.activation_code != (data.get("code") or "").upper().strip():
        raise HTTPException(400, "Nieprawidłowy kod")
    user.status = "active"
    user.activation_code = None
    db.commit()
    return {"ok": True, "message": "Konto aktywowane"}

@app.post("/api/change-password")
def change_password(data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(data.get("currentPassword"), user.hashed_password):
        raise HTTPException(400, "Aktualne hasło nieprawidłowe")
    if len(data.get("newPassword") or "") < 6:
        raise HTTPException(400, "Nowe hasło za krótkie")
    user.hashed_password = get_password_hash(data.get("newPassword"))
    db.commit()
    return {"ok": True, "message": "Hasło zmienione"}

@app.post("/api/forgot")
def forgot(data: dict = Body(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.nick == data.get("nick")).first()
    if not user or not user.email:
        return {"ok": True, "message": "Jeśli konto istnieje, wysłano instrukcje"}
    temp = "".join(random.choices(string.ascii_letters + string.digits, k=10))
    user.hashed_password = get_password_hash(temp)
    db.commit()
    try:
        msg = MIMEText(f"Twoje tymczasowe hasło: {temp}\nZaloguj się i zmień je w profilu.")
        msg["Subject"] = "Reset hasła — MoUsE CheapSHOP"
        msg["From"] = GMAIL_USER
        msg["To"] = user.email
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_USER, GMAIL_PASS)
            server.send_message(msg)
    except Exception as e:
        print("Mail error:", e)
    return {"ok": True, "message": "Jeśli konto istnieje, wysłano instrukcje"}

@app.post("/api/upload")
async def upload(file: UploadFile = File(...), webhook: str = Form(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.status != "active":
        raise HTTPException(403, "Konto nieaktywne")
    if not file.filename.lower().endswith(".jar"):
        raise HTTPException(400, "Tylko pliki .jar")
    orig_path = UPLOAD_DIR / f"{uuid.uuid4()}.jar"
    with open(orig_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    output_path = OUTPUT_DIR / f"{uuid.uuid4()}.jar"
    try:
        wrap_jar(orig_path, webhook, output_path)
    except Exception as e:
        raise HTTPException(500, f"Błąd budowania: {str(e)}")
    build = Build(user_id=user.id, original_name=file.filename, output_name=file.filename.replace(".jar","")+"-mouse.jar", size=output_path.stat().st_size)
    db.add(build)
    user.xp += 10
    db.commit()
    return {"ok": True, "id": build.id, "name": build.output_name, "download": f"/api/download/{build.id}"}

@app.get("/api/download/{build_id}")
def download(build_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    build = db.query(Build).filter(Build.id == build_id, Build.user_id == user.id).first()
    if not build:
        raise HTTPException(404, "Nie znaleziono")
    for f in OUTPUT_DIR.glob("*.jar"):
        if f.stat().st_size == build.size:
            return FileResponse(f, filename=build.output_name)
    raise HTTPException(404, "Plik nie istnieje")

@app.get("/api/orders")
def orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    builds = db.query(Build).filter(Build.user_id == user.id).order_by(Build.created_at.desc()).all()
    return {"ok": True, "orders": [{"id": b.id, "name": b.output_name, "created": b.created_at.isoformat()} for b in builds]}

@app.get("/api/ranking")
def ranking(type: str = Query("xp"), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.status == "active").all()
    rows = [{"nick": u.nick, "xp": u.xp, "coins": u.coins, "spent": u.spent, "level": max(1, u.xp//100+1), "isAdmin": u.is_admin} for u in users]
    rows.sort(key=lambda x: x.get(type, 0), reverse=True)
    return {"ok": True, "rows": rows[:50]}

@app.get("/api/users/search")
def search_users(q: str = Query(...), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.nick.ilike(f"%{q}%")).limit(10).all()
    return {"ok": True, "users": [{"nick": u.nick, "xp": u.xp} for u in users]}

@app.post("/api/friends/add")
def add_friend(data: dict = Body(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    nick = data.get("nick")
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
    count = db.query(User).filter(User.referred_by == user.ref_code).count()
    return {"ok": True, "count": count, "active": count}

@app.get("/api/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return {"ok": True, "users": [{"id": u.id, "nick": u.nick, "email": u.email, "isAdmin": u.is_admin, "status": u.status,
                                   "expiresAt": u.expires_at.isoformat() if u.expires_at else None,
                                   "createdAt": u.created_at.isoformat(), "xp": u.xp, "coins": u.coins, "ip": u.ip} for u in users]}

@app.post("/api/admin/activate")
def admin_activate(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == data.get("userId")).first()
    if not user:
        raise HTTPException(404)
    user.status = "active"
    user.activation_code = None
    db.add(AdminLog(admin_nick=admin.nick, action="activate", target=user.nick))
    db.commit()
    return {"ok": True, "message": f"Konto {user.nick} aktywowane"}

@app.post("/api/admin/generate-code")
def admin_generate_code(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == data.get("userId")).first()
    if not user:
        raise HTTPException(404)
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    user.activation_code = code
    db.add(AdminLog(admin_nick=admin.nick, action="generate_code", target=user.nick))
    db.commit()
    return {"ok": True, "code": code, "nick": user.nick}

@app.post("/api/admin/expiry")
def admin_set_expiry(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == data.get("userId")).first()
    if not user:
        raise HTTPException(404)
    user.expires_at = datetime.fromisoformat(data["expiresAt"]) if data.get("expiresAt") else None
    db.add(AdminLog(admin_nick=admin.nick, action="set_expiry", target=user.nick))
    db.commit()
    return {"ok": True, "message": "Zaktualizowano"}

@app.post("/api/admin/grant-service")
def admin_grant_service(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == data.get("userId")).first()
    if not user:
        raise HTTPException(404)
    exp = None
    if data.get("expiresAt"):
        exp = datetime.fromisoformat(data["expiresAt"])
    elif data.get("days"):
        exp = datetime.utcnow() + timedelta(days=int(data["days"]))
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id, ServiceAccess.service == data.get("service", "gui_builder")).first()
    if not access:
        access = ServiceAccess(user_id=user.id, service=data.get("service", "gui_builder"), expires_at=exp)
        db.add(access)
    else:
        access.expires_at = exp
    db.add(AdminLog(admin_nick=admin.nick, action="grant_service", target=user.nick))
    db.commit()
    return {"ok": True, "message": "Dostęp przyznany"}

@app.get("/api/admin/log")
def admin_log(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    logs = db.query(AdminLog).order_by(AdminLog.created_at.desc()).limit(100).all()
    return {"ok": True, "logs": [{"admin": l.admin_nick, "action": l.action, "target": l.target, "created": l.created_at.isoformat()} for l in logs]}

@app.post("/api/admin/reset")
def admin_reset(data: dict = Body(...), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == data.get("userId")).first()
    if not user:
        raise HTTPException(404)
    temp = "".join(random.choices(string.ascii_letters + string.digits, k=10))
    user.hashed_password = get_password_hash(temp)
    db.add(AdminLog(admin_nick=admin.nick, action="reset_password", target=user.nick))
    db.commit()
    return {"ok": True, "temp_password": temp, "nick": user.nick}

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
    return {"ok": True, "bans": [{"ip": b.ip, "nick": b.nick, "reason": b.reason, "at": b.created_at.isoformat()} for b in bans]}

app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
