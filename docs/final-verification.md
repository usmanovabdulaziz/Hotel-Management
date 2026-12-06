# P12c final verification record

## Checks completed in the build environment

- Python unit/API suite: **45 tests passed**.
- `python -m compileall -q hotel_booking main.py tools/check_architecture.py`: passed.
- `python main.py demo`: passed.
- `python main.py race`: passed; exactly one in-memory booking wins the overlap race.
- `python tools/check_architecture.py`: **3 architecture boundaries KEPT**.
- `docker-compose.yml` and `docs/openapi.yaml`: YAML parsed successfully; OpenAPI local response references checked.
- `docs/diagrams.drawio`: XML parsed successfully.
- Project imports (`main`, saga API, broker, email service and version store): passed.

## Checks not executable in this build environment

- `lint-imports` could not be invoked because import-linter is not installed in the build container and package-network access is unavailable. It remains declared in `requirements.txt`; run it in the project virtual environment.
- Docker is not installed in the build container. PostgreSQL migrations, Redis AOF/Streams, the real two-database saga, and forced-process-crash recovery were therefore not integration-tested here. Follow `docs/p12c-setup.md` on the local Kali/Docker environment before treating those infrastructure exercises as verified.
