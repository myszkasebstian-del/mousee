FROM python:3.11-slim-bookworm

RUN apt-get update && apt-get install -y openjdk-17-jdk-headless && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY . .

RUN javac --release 17 -cp "asm-9.7.jar:asm-tree-9.7.jar" utils/BytecodeInjector.java && \
    mv BytecodeInjector*.class utils/

RUN pip install --no-cache-dir -r requirements.txt

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
