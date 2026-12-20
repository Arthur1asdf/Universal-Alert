FROM mcr.microsoft.com/playwright/python@sha256:1d5f6a9023d01cfbde83df74ac04bd7993bdde2ca3533ae78d1d06db8a2bc9f2
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: "playwright==1.66.1"
USER pwuser
WORKDIR /tmp
ENTRYPOINT ["xvfb-run", "-a", "-s", "-screen 0 1440x960x24 -nolisten tcp", "python", "-B", "-u", "-c"]
