"""Database models. SQLite by default; nothing here is SQLite-specific.

A project holds the editable definition. A build is an immutable record of
one attempt: it snapshots the Containerfile, the resolved packages, the base
digest, file checksums and the log, so build #42 can still be explained
months later. A version is built once and never overwritten.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, create_engine, event, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

ACTIVE_STATES = ("queued", "preparing", "pulling", "building", "testing", "exporting")
BUILD_STATES = ACTIVE_STATES + ("ready", "failed", "cancelled")

#: A scan has its own lifecycle, separate from the build's. An image is
#: finished and downloadable whether or not it has been scanned, so a scan
#: never holds a build back; 'exporting' is the temporary export a scan may
#: need before it can start, which is slow enough to be worth showing.
SCAN_ACTIVE_STATES = ("queued", "exporting", "scanning")
SCAN_STATES = SCAN_ACTIVE_STATES + ("completed", "failed")


def _uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(63), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    repository: Mapped[str] = mapped_column(String(200))
    template: Mapped[str] = mapped_column(String(80), default="Custom")
    mode: Mapped[str] = mapped_column(String(16), default="gui")  # gui | advanced
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    containerfile: Mapped[str] = mapped_column(Text, default="")
    next_version: Mapped[str] = mapped_column(String(32), default="1.0.0")
    # Base image pinned by digest so rebuilds do not silently follow a moved tag.
    base_image: Mapped[str | None] = mapped_column(String(255))
    base_digest: Mapped[str | None] = mapped_column(String(80))
    base_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    base_upstream_digest: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    builds: Mapped[list["Build"]] = relationship(back_populates="project", cascade="all, delete-orphan",
                                                 order_by="Build.number.desc()")

    @property
    def base_update_available(self) -> bool:
        return bool(self.base_digest and self.base_upstream_digest and self.base_digest != self.base_upstream_digest)


class Build(Base):
    __tablename__ = "builds"
    __table_args__ = (UniqueConstraint("project_id", "version", name="uq_build_project_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # Allocated by next_build_number(): SQLite only auto-increments integer primary keys,
    # and the primary key here is a UUID so builds can be referenced before insert.
    number: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    version: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(String(32), default="build")  # build | rebuild | base_update | security | clone
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    # Deferred: up to 500 kB per build, read only by the build page and the log
    # stream. Without it every list, poll and dashboard query loaded every log.
    log: Mapped[str] = mapped_column(Text, default="", deferred=True)

    # Immutable snapshot of exactly what was built.
    mode: Mapped[str] = mapped_column(String(16), default="gui")
    containerfile: Mapped[str] = mapped_column(Text, default="")
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    packages: Mapped[list] = mapped_column(JSON, default=list)
    files: Mapped[list] = mapped_column(JSON, default=list)
    architecture: Mapped[str] = mapped_column(String(16), default="amd64")
    base_image: Mapped[str | None] = mapped_column(String(255))
    base_digest: Mapped[str | None] = mapped_column(String(80))

    # Result.
    image_ref: Mapped[str | None] = mapped_column(String(255))
    image_id: Mapped[str | None] = mapped_column(String(80))
    image_digest: Mapped[str | None] = mapped_column(String(80))
    image_size: Mapped[int | None] = mapped_column(BigInteger)
    export_path: Mapped[str | None] = mapped_column(String(500))
    export_sha256: Mapped[str | None] = mapped_column(String(64))
    export_size: Mapped[int | None] = mapped_column(BigInteger)
    airgap_path: Mapped[str | None] = mapped_column(String(500))
    airgap_sha256: Mapped[str | None] = mapped_column(String(64))
    airgap_size: Mapped[int | None] = mapped_column(BigInteger)
    #: Split download of the export: part offsets, sizes and checksums. The
    #: parts are byte ranges of export_path, not files of their own; see
    #: services/splitting.py. Describes one exact archive and is ignored
    #: once that archive changes.
    export_parts: Mapped[dict | None] = mapped_column(JSON)

    #: Training images only: results of the checks run in (or reported for)
    #: this exact image, {"results": {check id: result}}. Never copied from
    #: another build: results describe one image.
    checks: Mapped[dict | None] = mapped_column(JSON)
    #: AI/ML images only: extra archives made on request ({"exports": {format: {...}}}).
    aiml: Mapped[dict | None] = mapped_column(JSON)
    #: LLM stack builds: the last Air-Gap Validation report uploaded from the target host, as LayerSmith
    #: checked it (airgap/validation.py; the verdict is recomputed, never taken from the file).
    airgap_report: Mapped[dict | None] = mapped_column(JSON)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    project: Mapped[Project] = relationship(back_populates="builds")

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


class Scan(Base):
    """One scan of one immutable image.

    Scans hang off the image digest, not just the build: a rescan months
    later is a new row for the same digest, so 'what did we know, and when'
    stays answerable. Findings live in their own table.
    """

    __tablename__ = "scans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    build_id: Mapped[str] = mapped_column(ForeignKey("builds.id"), index=True)
    #: The immutable identity that was scanned. A scan is only ever shown for
    #: the digest it actually ran against.
    image_digest: Mapped[str | None] = mapped_column(String(80), index=True)
    image_id: Mapped[str | None] = mapped_column(String(80))

    state: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(16), default="build")  # build (automatic) | manual
    kinds: Mapped[list] = mapped_column(JSON, default=list)

    scanner: Mapped[str] = mapped_column(String(32), default="")
    scanner_version: Mapped[str] = mapped_column(String(32), default="")
    database_version: Mapped[str | None] = mapped_column(String(32))
    database_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    database_offline: Mapped[bool] = mapped_column(default=False)

    #: existing_export | temporary_export - troubleshooting detail, not a
    #: headline: it explains why one scan took much longer than another.
    archive_source: Mapped[str | None] = mapped_column(String(24))
    #: Set when the scanner named an image identity we do not recognise.
    #: Not a failure: runtimes identify images at different levels, and the
    #: archive itself is verified before it is ever handed over.
    identity_note: Mapped[str | None] = mapped_column(Text)

    #: {kind: {severity: count}}, so a new finding kind needs no migration.
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    total: Mapped[int] = mapped_column(Integer, default=0)

    sbom_format: Mapped[str | None] = mapped_column(String(16))
    sbom_path: Mapped[str | None] = mapped_column(String(500))
    sbom_sha256: Mapped[str | None] = mapped_column(String(64))
    sbom_components: Mapped[int | None] = mapped_column(Integer)
    report_path: Mapped[str | None] = mapped_column(String(500))

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set here rather than by the database: CURRENT_TIMESTAMP in SQLite has
    # one-second resolution, and two scans of one image easily share a second.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    findings: Mapped[list["ScanFinding"]] = relationship(back_populates="scan", cascade="all, delete-orphan")

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


class ScanFinding(Base):
    """One finding, in fields no particular scanner's vocabulary decided."""

    __tablename__ = "scan_findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)  # vulnerability | secret | misconfiguration
    severity: Mapped[str] = mapped_column(String(10), index=True)
    identifier: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(Text, default="")
    target: Mapped[str] = mapped_column(String(500), default="")
    package_name: Mapped[str | None] = mapped_column(String(200))
    installed_version: Mapped[str | None] = mapped_column(String(80))
    fixed_version: Mapped[str | None] = mapped_column(String(80))
    url: Mapped[str | None] = mapped_column(String(500))
    #: A description of a secret match; never the secret itself.
    masked_match: Mapped[str | None] = mapped_column(String(120))

    scan: Mapped[Scan] = relationship(back_populates="findings")


class Blob(Base):
    """An uploaded file or fetched tool binary, stored once per checksum."""

    __tablename__ = "blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16), default="file")  # file | tool
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmModel(Base):
    """An LLM downloaded from Hugging Face for offline use in GPU images.

    Stored once, as a plain folder under the model directory; the split
    download is a tar stream generated from that folder (services/vtar.py),
    so a model is never copied. `files` and `parts` describe one exact
    revision and are checked against what is on disk before anything is
    served.
    """

    __tablename__ = "llm_models"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    #: Folder name under the model directory and under /models on the GPU host.
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    repo_id: Mapped[str] = mapped_column(String(200), index=True)
    #: The commit the files came from; a branch name is resolved at download.
    revision: Mapped[str | None] = mapped_column(String(64))
    requested_revision: Mapped[str] = mapped_column(String(100), default="main")
    catalog_key: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(String(500))
    #: [{"name", "size", "sha256"}] - the files the folder holds.
    files: Mapped[list] = mapped_column(JSON, default=list)
    #: Split download of the tar stream; same shape as Build.export_parts.
    parts: Mapped[dict | None] = mapped_column(JSON)
    total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    done_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    license: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Setting(Base):
    """Operator-editable settings that override the environment defaults."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


def next_build_number(session) -> int:
    """Next global build number. Call inside the transaction that inserts the build."""
    highest = session.query(func.max(Build.number)).scalar()
    return int(highest or 0) + 1


def make_engine(database_url: str):
    """Engine for the API threads and the build worker thread.

    SQLite needs two settings to survive that: WAL so a reader does not block
    the writer (the UI polls while a build writes), and a busy timeout so a
    concurrent write waits instead of failing immediately with
    "database is locked".
    """
    if not database_url.startswith("sqlite"):
        return create_engine(database_url, future=True)

    engine = create_engine(database_url, future=True, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def make_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def create_all(engine) -> None:
    Base.metadata.create_all(engine)
    add_missing_columns(engine)


def add_missing_columns(engine) -> None:
    """Add nullable columns introduced after a database was created.

    create_all() makes missing tables but never alters existing ones. New
    columns are always nullable, so an ALTER TABLE ... ADD COLUMN is enough
    and old rows simply read as NULL. Anything more involved needs a real
    migration.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if not inspector.has_table(table.name):
                continue
            present = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name not in present:
                    if not column.nullable:
                        raise RuntimeError(f"Cannot add non-nullable column {table.name}.{column.name} in place")
                    kind = column.type.compile(dialect=engine.dialect)
                    connection.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}'))
