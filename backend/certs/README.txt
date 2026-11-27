Put extra trusted root certificates here, in PEM / Base-64 format (.crt or .pem).

You only need this if model downloads fail with:
  x509: certificate signed by unknown authority

That error means your antivirus or company network inspects HTTPS traffic.
Export its root certificate (see backend/README.md, "Certificate errors when pulling")
into this folder, then run:  docker compose up -d --force-recreate
