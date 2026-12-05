FROM alpine:3.25 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apk add --no-cache python3
WORKDIR /opt/samba-gui

# Samba server plus the sync process that applies changes live.
FROM base AS samba
# Same ids as the files already on disk.
RUN addgroup -g 101 smb \
    && adduser -D -H -u 100 -G smb -h /tmp -s /sbin/nologin smbuser \
    && apk add --no-cache samba-server samba-common-tools samba-client tini
COPY app app
EXPOSE 139 445
HEALTHCHECK --interval=60s --timeout=15s CMD smbclient -L localhost -U % -m SMB3 >/dev/null
ENTRYPOINT ["/sbin/tini", "--", "python3", "-m", "app.sync"]

# Web GUI. No Samba, no Docker access, no shared files.
FROM base AS gui
RUN apk add --no-cache py3-flask py3-waitress
COPY app app
EXPOSE 8445
CMD ["python3", "-m", "app.web"]

# Runs all tests, including a real smbd, inside one disposable container:
#   docker build --target test -t samba-test . && docker run --rm samba-test
FROM samba AS test
RUN apk add --no-cache py3-flask py3-waitress py3-pytest
COPY tests tests
HEALTHCHECK NONE
ENTRYPOINT []
CMD ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]
