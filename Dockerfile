FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/app/data/santa.sqlite3
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -c "from cryptography.fernet import Fernet; import aiogram, aiohttp, dotenv"

COPY santa/ santa/
COPY assets/ assets/
COPY main.py backup.py ./
RUN python main.py --help

CMD ["python", "main.py"]
