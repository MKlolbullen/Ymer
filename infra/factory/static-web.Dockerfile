# Sandbox image for the "static-web" stack: Node for `node --test`. No packages are
# installed at run time (builds have no network), so everything a test needs is here.
FROM node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
WORKDIR /work
