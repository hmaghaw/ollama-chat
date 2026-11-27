Put extra trusted root certificates here as .crt files (PEM / Base-64), then rebuild:
  docker compose up -d --build

You need this if the build fails on "pip install" with an SSL / certificate error.
That happens when antivirus (e.g. Kaspersky) or a company proxy inspects HTTPS traffic.
You can use the same file as backend/certs/kaspersky-root.crt. It must end in .crt.
