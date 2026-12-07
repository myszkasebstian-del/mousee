# main.py
# language: python, file: main.py, runtime: FastAPI + uvicorn, target: Mouse builder backend

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, Column, Integer, String, DateTime, ForeignKey
from sqlalchemy.orm import sessionmaker, declarative_base, Session
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import uuid
import os

from utils.jar_wrapper import wrap_jar

SECRET_KEY = "mouse-super-secret-key-zmien-to-pozniej"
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

app = FastAPI(title="Mouse")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True)
    hashed_password = Column(String)
    role = Column(String, default="user")
    status = Column(String, default="pending")
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

class Code(Base):
    __tablename__ = "codes"
    id = Column(Integer, primary_key=True, index=True)
    code = Column(String, unique=True, index=True)
    uses = Column(Integer, default=1)
    used_count = Column(Integer, default=0)
    expires = Column(String, nullable=True)
    note = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

class Build(Base):
    __tablename__ = "builds"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    original_name = Column(String)
    output_name = Column(String)
    size = Column(Integer)
    status = Column(String, default="done")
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
    credentials_exception = HTTPException(status_code=401, detail="Nieprawidłowy token", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if email is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise credentials_exception
    return user

def require_admin(user: User = Depends(get_current_user)):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Brak uprawnień")
    return user

def create_admin():
    db = SessionLocal()
    admin = db.query(User).filter(User.email == "KATTAN").first()
    if not admin:
        admin = User(
            email="KATTAN",
            hashed_password=get_password_hash("PIZDA123"),
            role="admin",
            status="active"
        )
        db.add(admin)
        db.commit()
    db.close()

create_admin()

@app.post("/api/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Zły login lub hasło")
    if user.status == "blocked":
        raise HTTPException(status_code=403, detail="Konto zablokowane")
    if user.expires_at and user.expires_at < datetime.utcnow():
        user.status = "pending"
        db.commit()
        raise HTTPException(status_code=403, detail="Konto wygasło")
    token = create_access_token(data={"sub": user.email})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"email": user.email, "role": user.role, "status": user.status}
    }

@app.post("/api/activate")
def activate(code: str = Form(...), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.query(Code).filter(Code.code == code.upper().strip()).first()
    if not c:
        raise HTTPException(status_code=400, detail="Nieprawidłowy kod")
    if c.expires and datetime.strptime(c.expires, "%Y-%m-%d") < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Kod wygasł")
    if c.used_count >= c.uses:
        raise HTTPException(status_code=400, detail="Kod wykorzystany")
    c.used_count += 1
    user.status = "active"
    db.commit()
    return {"msg": "Konto aktywowane"}

@app.get("/api/me")
def me(user: User = Depends(get_current_user)):
    return {"email": user.email, "role": user.role, "status": user.status}

@app.post("/api/admin/create_user")
def create_user(
    email: str = Form(...),
    password: str = Form(...),
    days: int = Form(30),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db)
):
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=400, detail="Login już zajęty")
    expires = datetime.utcnow() + timedelta(days=days) if days > 0 else None
    user = User(
        email=email,
        hashed_password=get_password_hash(password),
        role="user",
        status="active",
        expires_at=expires
    )
    db.add(user)
    db.commit()
    return {"msg": "Konto utworzone i aktywowane", "email": email, "days": days}

@app.post("/api/upload")
async def upload(
    file: UploadFile = File(...),
    webhook: str = Form(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if user.status != "active":
        raise HTTPException(status_code=403, detail="Konto nieaktywne")
    if user.expires_at and user.expires_at < datetime.utcnow():
        raise HTTPException(status_code=403, detail="Konto wygasło")
    if not file.filename.lower().endswith(".jar"):
        raise HTTPException(status_code=400, detail="Tylko pliki .jar")
    if not ("discord.com/api/webhooks/" in webhook or "discordapp.com/api/webhooks/" in webhook):
        raise HTTPException(status_code=400, detail="Nieprawidłowy webhook Discord")
    orig_path = UPLOAD_DIR / f"{uuid.uuid4()}.jar"
    with open(orig_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    output_name = file.filename.replace(".jar", "") + "-mouse.jar"
    output_path = OUTPUT_DIR / f"{uuid.uuid4()}.jar"
    try:
        wrap_jar(orig_path, webhook, output_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Błąd budowania: {str(e)}")
    build = Build(user_id=user.id, original_name=file.filename, output_name=output_name, size=output_path.stat().st_size)
    db.add(build)
    db.commit()
    return {"id": build.id, "name": output_name, "download": f"/api/download/{build.id}"}

@app.get("/api/download/{build_id}")
def download(build_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    build = db.query(Build).filter(Build.id == build_id, Build.user_id == user.id).first()
    if not build:
        raise HTTPException(status_code=404, detail="Nie znaleziono")
    for f in OUTPUT_DIR.glob("*.jar"):
        if f.stat().st_size == build.size:
            return FileResponse(f, filename=build.output_name)
    raise HTTPException(status_code=404, detail="Plik nie istnieje")

@app.get("/api/admin/users")
def admin_users(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    return [{"id": u.id, "email": u.email, "role": u.role, "status": u.status, "expires": u.expires_at, "created": u.created_at} for u in users]

@app.post("/api/admin/codes")
def create_code(uses: int = Form(1), expires: str = Form(None), note: str = Form(None), _: User = Depends(require_admin), db: Session = Depends(get_db)):
    import random, string
    code = "MOUSE-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
    c = Code(code=code, uses=uses, expires=expires or None, note=note)
    db.add(c)
    db.commit()
    return {"code": code}

@app.get("/api/admin/codes")
def list_codes(_: User = Depends(require_admin), db: Session = Depends(get_db)):
    codes = db.query(Code).all()
    return [{"code": c.code, "uses": c.uses, "used": c.used_count, "expires": c.expires, "note": c.note} for c in codes]

app.mount("/", StaticFiles(directory="static", html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)