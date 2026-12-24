# syntax=docker/dockerfile:1
# The last stage is the dashboard of MoneyPrinterV2 with Firefox, see docs/Docker.md.
# The stage "hosted" is for many users and has no browser, see docs/Hosting.md.
FROM python:3.12-slim AS base

# The Noto fonts are for captions in languages that fonts/bold_font.ttf cannot show
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates fonts-noto-cjk fonts-noto-core tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# The packages for NVIDIA graphics cards are several GB, and the container does not use them
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install --no-cache-dir -r requirements.txt

COPY LICENSE config.example.json ./
COPY fonts fonts
COPY scripts scripts
COPY src src

# config.json is a link into a folder: a mounted single file could not be replaced when the
# settings are saved. Everything the app writes to is open for any user, because compose.yaml
# runs it with the user ID of whoever owns the folders on the host.
RUN useradd --uid 1000 --create-home mpv2 \
    && mkdir -p /config /profiles .mp output Songs /home/mpv2/.cache \
    && ln -s /config/config.json config.json \
    && chown mpv2:mpv2 /config /profiles .mp output Songs /home/mpv2/.cache \
    && chmod 1777 /config /profiles .mp output Songs /home/mpv2 /home/mpv2/.cache

ENV HOME=/home/mpv2 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8765


FROM base AS hosted

ENV PYTHONPATH=/app/src
RUN rm config.json && mkdir /data && chown mpv2:mpv2 /data

USER mpv2
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s CMD ["python", "-m", "hosted", "health"]
CMD ["python", "-m", "hosted", "serve", "--host", "0.0.0.0"]


FROM base

ARG GECKODRIVER_VERSION=0.37.1
ARG GECKODRIVER_SHA256_AMD64=e815130ea95983e162ae91843b48d3a3ce991735635fce83a647afde21e09f7e
ARG GECKODRIVER_SHA256_ARM64=8fd90b951422fbad5b56539fb344dff66eb3f986d615d8d6fde9f1f62dad610c

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl firefox-esr \
    && case "$(dpkg --print-architecture)" in \
        amd64) name=linux64; sha256="$GECKODRIVER_SHA256_AMD64" ;; \
        arm64) name=linux-aarch64; sha256="$GECKODRIVER_SHA256_ARM64" ;; \
        *) echo "There is no geckodriver for this architecture" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /tmp/geckodriver.tar.gz "https://github.com/mozilla/geckodriver/releases/download/v${GECKODRIVER_VERSION}/geckodriver-v${GECKODRIVER_VERSION}-${name}.tar.gz" \
    && echo "$sha256  /tmp/geckodriver.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/geckodriver.tar.gz -C /usr/local/bin geckodriver \
    && rm /tmp/geckodriver.tar.gz \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# There is no display. A profile from a newer Firefox may be used with this one.
ENV MOZ_ALLOW_DOWNGRADE=1 \
    MOZ_HEADLESS=1

USER mpv2

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/', timeout=4)"]

# Other addresses than localhost need a dashboard_password in config.json
CMD ["python", "src/cli.py", "dashboard", "--host", "0.0.0.0", "--no-browser"]
