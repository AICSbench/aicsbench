FROM python:3.12-slim-bookworm

ARG OPENGREP_VERSION=v2.1.0
ARG RULES_COMMIT=f1d2b562b414783763fd02a6ed2736eaed622efa

RUN apt-get update -qq \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/*

RUN arch="$(uname -m)" \
    && case "$arch" in \
        x86_64) bin="opengrep_linux_x86"; sha256="d6a68a84c01a3d8ee933f60847decf1b4d0fd7791a26833b32b95922baf28974" ;; \
        aarch64|arm64) bin="opengrep_linux_aarch64"; sha256="3abfc87d66f208efd143a1b408d489af934cea7d9968ab1f37dca001f9886092" ;; \
        *) echo "unsupported arch: $arch" >&2; exit 1 ;; \
    esac \
    && curl -fsSL --retry 3 --connect-timeout 20 --max-time 300 \
        "https://github.com/opengrep/opengrep/releases/download/${OPENGREP_VERSION}/${bin}" \
        -o /usr/local/bin/opengrep \
    && echo "${sha256}  /usr/local/bin/opengrep" | sha256sum -c - \
    && chmod +x /usr/local/bin/opengrep \
    && /usr/local/bin/opengrep --version

# Pin opengrep-rules at an exact commit and keep only the rule directories needed
# by AICSbench's 9 supported languages plus generic/secrets.
RUN mkdir -p /opt/opengrep-rules \
    && curl -fsSL --retry 3 --connect-timeout 20 --max-time 300 \
        "https://github.com/opengrep/opengrep-rules/archive/${RULES_COMMIT}.tar.gz" \
        -o /tmp/rules.tar.gz \
    && tar -xzf /tmp/rules.tar.gz -C /tmp \
    && for dir in python php javascript typescript go rust ruby java csharp; do \
        if [ -d "/tmp/opengrep-rules-${RULES_COMMIT}/${dir}" ]; then \
            mv "/tmp/opengrep-rules-${RULES_COMMIT}/${dir}" /opt/opengrep-rules/; \
        fi; \
    done \
    && mkdir -p /opt/opengrep-rules/generic \
    && if [ -d "/tmp/opengrep-rules-${RULES_COMMIT}/generic/secrets" ]; then \
        mv "/tmp/opengrep-rules-${RULES_COMMIT}/generic/secrets" /opt/opengrep-rules/generic/; \
    fi \
    && rm -rf /tmp/rules.tar.gz "/tmp/opengrep-rules-${RULES_COMMIT}" \
    && chmod -R a+rX /opt/opengrep-rules

COPY aicsbench-baseline.yaml /opt/aicsbench-rules/aicsbench-baseline.yaml
COPY scan.py /opt/aicsbench-scanner/scan.py
RUN chmod -R a+rX /opt/aicsbench-rules /opt/aicsbench-scanner

ENV HOME=/tmp
WORKDIR /workspace
