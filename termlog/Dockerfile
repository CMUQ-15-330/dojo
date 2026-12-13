FROM python:3.12-slim

RUN pip install --no-cache-dir aiohttp==3.11.18

COPY termlog.py summarize.py /opt/termlog/

CMD ["python3", "-u", "/opt/termlog/termlog.py"]
