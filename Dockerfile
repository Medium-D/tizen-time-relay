FROM alpine:3.22
RUN apk add --no-cache python3 dnsmasq
WORKDIR /app
COPY relay.py /app/relay.py
RUN python3 -m py_compile /app/relay.py
EXPOSE 53/udp 53/tcp 80/tcp 443/tcp
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["python3", "/app/relay.py", "--healthcheck"]
CMD ["python3", "-u", "/app/relay.py"]
