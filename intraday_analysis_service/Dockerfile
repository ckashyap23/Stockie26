FROM python:3.12-slim

# IST everywhere; the scheduler itself is explicit about IST.
ENV TZ=Asia/Kolkata \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*

# Railway Root Directory = intraday_analysis_service, so the build context is this folder. It is copied in
# as the package of the same name, so `python -m intraday_analysis_service...` works from /srv.
WORKDIR /srv
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY . /srv/intraday_analysis_service

RUN useradd --create-home intraday
USER intraday

# A worker, not a web service: one process runs every job at its IST time (jobs.py), across days.
CMD ["python", "-m", "intraday_analysis_service.scheduler", "--forever"]
