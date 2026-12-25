# scrabble - Developed by acidvegas in Python (https://github.com/acidvegas)
# Dockerfile

FROM python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc

# Set working directory
WORKDIR /app

# Copy requirements files
COPY requirements.txt build-requirements.txt ./

# Set up Python environment and install dependencies
# zope.interface (a gevent dependency) has no musl wheel, so build its pure-python version
# every package must match a hash in the requirements files, including the setuptools that does that build
RUN python3 -m pip install --no-cache-dir --require-hashes --only-binary :all: -r build-requirements.txt \
	&& PURE_PYTHON=1 python3 -m pip install --no-cache-dir --require-hashes --only-binary :all: --no-binary zope.interface --no-build-isolation -r requirements.txt \
	&& python3 -m pip uninstall -y setuptools

# Cleanup the python requirements files (not needed at runtime)
RUN rm requirements.txt build-requirements.txt

# Copy only the necessary application files
COPY scrabble/ .

# Persistent data directory (mount a volume here for room/metrics persistence)
ENV SCRABBLE_DATA_DIR=/data
# Run as an unprivileged user that owns only the data directory
RUN adduser -D -u 10105 app && mkdir -p /data && chown app:app /data

# Write app logs to docker logs immediately
ENV PYTHONUNBUFFERED=1

EXPOSE 1337

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD wget -qO- http://127.0.0.1:1337/healthz || exit 1

USER app

# Start gunicorn with a single gevent worker (room state lives in process memory)
CMD ["gunicorn", "--worker-class", "gevent", "--workers", "1", "--worker-connections", "1000", "--graceful-timeout", "5", "--bind", "0.0.0.0:1337", "app:app"]
