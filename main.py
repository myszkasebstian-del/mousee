# main.py
# language: python, file: main.py, runtime: FastAPI + uvicorn + SQLite, target: Mouse CheapSHOP backend

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, status, Query, Body
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, DateTime, Boolean, ForeignKey, Text
from sqlalchemy.orm import sessionmaker, declarative_base, Session
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import uuid
import os
import random
import string

from utils.jar_wrapper import wrap_jar

SECRET_KEY = os.getenv("SECRET_KEY", "mouse-super-secret-key-zmien-to-pozniej")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7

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

app = FastAPI(title="Mouse CheapSHOP")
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
    credentials_exception = HTTPException(status_code=401, detail="Nieprawidłowy token")
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        nick: str = payload.get("sub")
        if nick is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    user = db.query(User).filter(User.nick == nick).first()
    if user is None:
        raise credentials_exception
    return user

def require_admin(user: User = Depends(get_current_user)):
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Brak uprawnień")
    return user

def log_admin(db: Session, admin: str, action: str, target: str = None):
    db.add(AdminLog(admin_nick=admin, action=action, target=target))
    db.commit()

def create_admin():
    db = SessionLocal()
    admin = db.query(User).filter(User.nick == "admin").first()
    if not admin:
        admin = User(
            nick="admin",
            hashed_password=get_password_hash("admin123"),
            is_admin=True,
            status="active",
            ref_code="ADMIN"
        )
        db.add(admin)
        db.commit()
    db.close()

create_admin()

@app.post("/api/register")
def register(nick: str = Form(None), password: str = Form(None), email: str = Form(None), ref: str = Form(None), data: dict = Body(None), db: Session = Depends(get_db)):
    if data:
        nick = data.get("nick") or nick
        password = data.get("password") or password
        email = data.get("email") or email
        ref = data.get("ref") or ref
    nick = (nick or "").strip()
    if len(nick) < 3:
        raise HTTPException(400, "Nick musi mieć co najmniej 3 znaki")
    if len(password or "") < 6:
        raise HTTPException(400, "Hasło musi mieć co najmniej 6 znaków")
    if db.query(User).filter(User.nick == nick).first():
        raise HTTPException(409, "Ten nick jest już zajęty")
    ref_code = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    user = User(nick=nick, email=email, hashed_password=get_password_hash(password), status="inactive", ref_code=ref_code, referred_by=ref)
    db.add(user)
    db.commit()
    return {"ok": True, "nick": nick, "message": "Konto utworzone, oczekuje na aktywację"}

@app.post("/api/login")
def login(nick: str = Form(None), password: str = Form(None), data: dict = Body(None), db: Session = Depends(get_db)):
    if data:
        nick = data.get("nick") or data.get("username") or nick
        password = data.get("password") or password
    user = db.query(User).filter(User.nick == nick).first()
    if not user or not verify_password(password, user.hashed_password):
        raise HTTPException(401, "Nieprawidłowy nick lub hasło")
    if user.status != "active":
        raise HTTPException(403, "Konto nie jest aktywne")
    if user.expires_at and user.expires_at < datetime.utcnow():
        raise HTTPException(403, "Konto wygasło")
    token = create_access_token(data={"sub": user.nick})
    return {
        "ok": True,
        "access_token": token,
        "token_type": "bearer",
        "user": {"nick": user.nick, "isAdmin": user.is_admin, "status": user.status, "expiresAt": user.expires_at.isoformat() if user.expires_at else None, "xp": user.xp, "coins": user.coins, "spent": user.spent}
    }

@app.post("/api/activate")
def activate(nick: str = Form(None), code: str = Form(None), data: dict = Body(None), db: Session = Depends(get_db)):
    if data:
        nick = data.get("nick") or nick
        code = data.get("code") or code
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono użytkownika")
    if user.status == "active":
        return {"ok": True, "message": "Konto już aktywne"}
    if not user.activation_code or user.activation_code != (code or "").upper().strip():
        raise HTTPException(400, "Nieprawidłowy kod")
    user.status = "active"
    user.activation_code = None
    db.commit()
    return {"ok": True, "message": "Konto aktywowane"}

@app.post("/api/change-password")
def change_password(currentPassword: str = Form(None), newPassword: str = Form(None), data: dict = Body(None), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if data:
        currentPassword = data.get("currentPassword") or currentPassword
        newPassword = data.get("newPassword") or newPassword
    if not verify_password(currentPassword, user.hashed_password):
        raise HTTPException(400, "Aktualne hasło nieprawidłowe")
    if len(newPassword or "") < 6:
        raise HTTPException(400, "Nowe hasło za krótkie")
    user.hashed_password = get_password_hash(newPassword)
    db.commit()
    return {"ok": True, "message": "Hasło zmienione"}

@app.post("/api/forgot")
def forgot(nick: str = Form(None), data: dict = Body(None), db: Session = Depends(get_db)):
    return {"ok": True, "message": "Jeśli konto istnieje, wysłano instrukcje (placeholder)"}

@app.post("/api/upload")
async def upload(file: UploadFile = File(...), webhook: str = Form(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.status != "active":
        raise HTTPException(403, "Konto nieaktywne")
    if user.expires_at and user.expires_at < datetime.utcnow():
        raise HTTPException(403, "Konto wygasło")
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id, ServiceAccess.service == "gui_builder").first()
    if access and access.expires_at and access.expires_at < datetime.utcnow():
        raise HTTPException(403, "Brak dostępu do usługi lub wygasł")
    if not file.filename.lower().endswith(".jar"):
        raise HTTPException(400, "Tylko pliki .jar")
    if not ("discord.com/api/webhooks/" in webhook or "discordapp.com/api/webhooks/" in webhook):
        raise HTTPException(400, "Nieprawidłowy webhook")
    orig_path = UPLOAD_DIR / f"{uuid.uuid4()}.jar"
    with open(orig_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    output_name = file.filename.replace(".jar", "") + "-mouse.jar"
    output_path = OUTPUT_DIR / f"{uuid.uuid4()}.jar"
    try:
        wrap_jar(orig_path, webhook, output_path)
    except Exception as e:
        raise HTTPException(500, f"Błąd budowania: {str(e)}")
    build = Build(user_id=user.id, original_name=file.filename, output_name=output_name, size=output_path.stat().st_size)
    db.add(build)
    user.xp += 10
    db.commit()
    return {"ok": True, "id": build.id, "name": output_name, "download": f"/api/download/{build.id}"}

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
    rows = []
    for u in users:
        rows.append({
            "nick": u.nick,
            "xp": u.xp,
            "coins": u.coins,
            "spent": u.spent,
            "level": max(1, u.xp // 100 + 1),
            "isAdmin": u.is_admin
        })
    key = type if type in ("xp", "coins", "spent") else "xp"
    rows.sort(key=lambda x: x[key], reverse=True)
    return {"ok": True, "rows": rows[:50]}

@app.get("/api/users/search")
def search_users(q: str = Query(...), db: Session = Depends(get_db)):
    users = db.query(User).filter(User.nick.ilike(f"%{q}%")).limit(10).all()
    return {"ok": True, "users": [{"nick": u.nick, "xp": u.xp} for u in users]}

@app.post("/api/friends/add")
def add_friend(nick: str = Form(None), data: dict = Body(None), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if data:
        nick = data.get("nick") or nick
    if nick == user.nick:
        raise HTTPException(400, "Nie możesz dodać siebie")
    existing = db.query(Friend).filter(Friend.user_id == user.id, Friend.friend_nick == nick).first()
    if existing:
        return {"ok": True, "status": existing.status}
    f = Friend(user_id=user.id, friend_nick=nick, status="pending")
    db.add(f)
    db.commit()
    return {"ok": True, "status": "pending"}

@app.post("/api/friends/remove")
def remove_friend(nick: str = Form(None), data: dict = Body(None), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if data:
        nick = data.get("nick") or nick
    db.query(Friend).filter(Friend.user_id == user.id, Friend.friend_nick == nick).delete()
    db.commit()
    return {"ok": True}

@app.get("/api/referrals")
def referrals(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    count = db.query(User).filter(User.referred_by == user.ref_code).count()
    return {"ok": True, "count": count, "active": count}

# Admin
@app.get("/api/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return {"ok": True, "users": [
        {"id": u.id, "nick": u.nick, "email": u.email, "isAdmin": u.is_admin, "status": u.status,
         "expiresAt": u.expires_at.isoformat() if u.expires_at else None,
         "createdAt": u.created_at.isoformat(), "xp": u.xp, "coins": u.coins} for u in users
    ]}

@app.post("/api/admin/activate")
def admin_activate(userId: int = Form(None), data: dict = Body(None), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if data:
        userId = data.get("userId") or userId
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    user.status = "active"
    user.activation_code = None
    log_admin(db, admin.nick, "activate", user.nick)
    db.commit()
    return {"ok": True, "message": f"Konto {user.nick} aktywowane"}

@app.post("/api/admin/generate-code")
def admin_generate_code(userId: int = Form(None), data: dict = Body(None), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if data:
        userId = data.get("userId") or userId
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    user.activation_code = code
    log_admin(db, admin.nick, "generate_code", user.nick)
    db.commit()
    return {"ok": True, "code": code, "nick": user.nick}

@app.post("/api/admin/expiry")
def admin_set_expiry(userId: int = Form(None), expiresAt: str = Form(None), data: dict = Body(None), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if data:
        userId = data.get("userId") or userId
        expiresAt = data.get("expiresAt") or expiresAt
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    user.expires_at = datetime.fromisoformat(expiresAt) if expiresAt else None
    log_admin(db, admin.nick, "set_expiry", user.nick)
    db.commit()
    return {"ok": True, "message": "Data wygaśnięcia zaktualizowana"}

@app.post("/api/admin/grant-service")
def admin_grant_service(userId: int = Form(None), service: str = Form("gui_builder"), days: int = Form(None), expiresAt: str = Form(None), data: dict = Body(None), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if data:
        userId = data.get("userId") or userId
        service = data.get("service") or service
        days = data.get("days") or days
        expiresAt = data.get("expiresAt") or expiresAt
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    exp = None
    if expiresAt:
        exp = datetime.fromisoformat(expiresAt)
    elif days:
        exp = datetime.utcnow() + timedelta(days=int(days))
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == userId, ServiceAccess.service == service).first()
    if not access:
        access = ServiceAccess(user_id=userId, service=service, expires_at=exp)
        db.add(access)
    else:
        access.expires_at = exp
    log_admin(db, admin.nick, "grant_service", f"{user.nick}:{service}")
    db.commit()
    return {"ok": True, "message": f"Dostęp do {service} przyznany"}

@app.get("/api/admin/log")
def admin_log(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    logs = db.query(AdminLog).order_by(AdminLog.created_at.desc()).limit(100).all()
    return {"ok": True, "logs": [{"admin": l.admin_nick, "action": l.action, "target": l.target, "created": l.created_at.isoformat()} for l in logs]}

@app.post("/api/admin/reset")
def admin_reset(userId: int = Form(None), data: dict = Body(None), admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if data:
        userId = data.get("userId") or userId
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    temp = "".join(random.choices(string.ascii_letters + string.digits, k=10))
    user.hashed_password = get_password_hash(temp)
    log_admin(db, admin.nick, "reset_password", user.nick)
    db.commit()
    return {"ok": True, "temp_password": temp, "nick": user.nick}

app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
