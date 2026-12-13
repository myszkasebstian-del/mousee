# main.py
# language: python, file: main.py, runtime: FastAPI + uvicorn + SQLite, target: Mouse CheapSHOP backend

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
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

engine = create_engine("sqlite:///./mouse.db", connect_args={"check_same_thread": False})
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
    hashed_password = Column(String)
    is_admin = Column(Boolean, default=False)
    status = Column(String, default="inactive")  # inactive / active
    expires_at = Column(DateTime, nullable=True)
    activation_code = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

class ServiceAccess(Base):
    __tablename__ = "service_access"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    service = Column(String)  # np. "rat_builder"
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

class Build(Base):
    __tablename__ = "builds"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    original_name = Column(String)
    output_name = Column(String)
    size = Column(Integer)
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

def create_admin():
    db = SessionLocal()
    admin = db.query(User).filter(User.nick == "admin").first()
    if not admin:
        admin = User(
            nick="admin",
            hashed_password=get_password_hash("admin123"),
            is_admin=True,
            status="active"
        )
        db.add(admin)
        db.commit()
    db.close()

create_admin()

@app.post("/api/register")
def register(nick: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    nick = nick.strip()
    if len(nick) < 3:
        raise HTTPException(400, "Nick musi mieć co najmniej 3 znaki")
    if len(password) < 6:
        raise HTTPException(400, "Hasło musi mieć co najmniej 6 znaków")
    if db.query(User).filter(User.nick == nick).first():
        raise HTTPException(409, "Ten nick jest już zajęty")
    user = User(nick=nick, hashed_password=get_password_hash(password), status="inactive")
    db.add(user)
    db.commit()
    return {"ok": True, "nick": nick, "message": "Konto utworzone, oczekuje na aktywację"}

@app.post("/api/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.nick == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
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
        "user": {"nick": user.nick, "isAdmin": user.is_admin, "status": user.status, "expiresAt": user.expires_at.isoformat() if user.expires_at else None}
    }

@app.post("/api/activate")
def activate(nick: str = Form(...), code: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.nick == nick).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono użytkownika")
    if user.status == "active":
        return {"ok": True, "message": "Konto już aktywne"}
    if not user.activation_code or user.activation_code != code.upper().strip():
        raise HTTPException(400, "Nieprawidłowy kod")
    user.status = "active"
    user.activation_code = None
    db.commit()
    return {"ok": True, "message": "Konto aktywowane"}

@app.post("/api/change-password")
def change_password(currentPassword: str = Form(...), newPassword: str = Form(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(currentPassword, user.hashed_password):
        raise HTTPException(400, "Aktualne hasło nieprawidłowe")
    if len(newPassword) < 6:
        raise HTTPException(400, "Nowe hasło za krótkie")
    user.hashed_password = get_password_hash(newPassword)
    db.commit()
    return {"ok": True, "message": "Hasło zmienione"}

@app.post("/api/upload")
async def upload(file: UploadFile = File(...), webhook: str = Form(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.status != "active":
        raise HTTPException(403, "Konto nieaktywne")
    if user.expires_at and user.expires_at < datetime.utcnow():
        raise HTTPException(403, "Konto wygasło")
    # Sprawdź dostęp do usługi rat_builder
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == user.id, ServiceAccess.service == "rat_builder").first()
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

# Admin
@app.get("/api/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return {"ok": True, "users": [
        {"id": u.id, "nick": u.nick, "isAdmin": u.is_admin, "status": u.status,
         "expiresAt": u.expires_at.isoformat() if u.expires_at else None,
         "createdAt": u.created_at.isoformat()} for u in users
    ]}

@app.post("/api/admin/activate")
def admin_activate(userId: int = Form(...), _: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    user.status = "active"
    user.activation_code = None
    db.commit()
    return {"ok": True, "message": f"Konto {user.nick} aktywowane"}

@app.post("/api/admin/generate-code")
def admin_generate_code(userId: int = Form(...), _: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    user.activation_code = code
    db.commit()
    return {"ok": True, "code": code, "nick": user.nick}

@app.post("/api/admin/expiry")
def admin_set_expiry(userId: int = Form(...), expiresAt: str = Form(None), _: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    user.expires_at = datetime.fromisoformat(expiresAt) if expiresAt else None
    db.commit()
    return {"ok": True, "message": "Data wygaśnięcia zaktualizowana"}

@app.post("/api/admin/grant-service")
def admin_grant_service(userId: int = Form(...), service: str = Form("rat_builder"), days: int = Form(None), expiresAt: str = Form(None), _: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == userId).first()
    if not user:
        raise HTTPException(404, "Nie znaleziono")
    exp = None
    if expiresAt:
        exp = datetime.fromisoformat(expiresAt)
    elif days:
        exp = datetime.utcnow() + timedelta(days=days)
    access = db.query(ServiceAccess).filter(ServiceAccess.user_id == userId, ServiceAccess.service == service).first()
    if not access:
        access = ServiceAccess(user_id=userId, service=service, expires_at=exp)
        db.add(access)
    else:
        access.expires_at = exp
    db.commit()
    return {"ok": True, "message": f"Dostęp do {service} przyznany"}

app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
