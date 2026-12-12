FROM python:3.11-slim-bookworm

RUN apt-get update && apt-get install -y openjdk-17-jdk-headless && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY . .

RUN set -euo pipefail && \
    rm -f utils/BytecodeInjector*.class BytecodeInjector*.class && \
    javac --release 17 \
      -cp "asm-9.7.jar:asm-tree-9.7.jar" \
      -d utils \
      utils/BytecodeInjector.java && \
    ls -la utils/BytecodeInjector*.class && \
    javap -v -cp "utils:asm-9.7.jar:asm-tree-9.7.jar" BytecodeInjector | grep -E "major version:\s+61\b" >/dev/null

RUN pip install --no-cache-dir -r requirements.txt

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
