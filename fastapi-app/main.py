import hmac
import logging
import os
import re
import sys                                       # [v7.1 Loki] 로그를 표준 출력으로 보내려고 추가
import threading
import time                                      # [v7.1 Loki] 요청 처리 시간을 재려고 추가
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import REGISTRY, Counter, Info
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from prometheus_fastapi_instrumentator import Instrumentator  # ← 추가
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Boolean, CheckConstraint, Date, Engine, Integer, String, create_engine, false, func, select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

VERSION = "v9.0.0"
MAX_TODOS = 500                                  # [A04] 항목 수 상한: 무제한으로 쌓여 표가 커지는 것을 막는다
MAX_ID = 2**31 - 1                               # PostgreSQL INTEGER 의 최댓값. 이보다 큰 id 는 DB 에 보내지 않고 404 로 답한다
DATE_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}")   # fromisoformat 은 "20261231" 같은 다른 형식도 받아서 먼저 거른다

BASE_DIR = Path(__file__).resolve().parent       # main.py 가 있는 폴더
INDEX_FILE = BASE_DIR / "templates" / "index.html"
STATIC_DIR = BASE_DIR / "static"

# [A05] 화면(HTML)에 붙이는 콘텐츠 보안 정책: 같은 출처의 스크립트와 스타일만 실행한다.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("todo")

# [v7.1 Loki] 액세스 로그: 요청 한 건당 한 줄을 표준 출력(stdout)으로 남긴다.
#   Docker 가 stdout 을 컨테이너 로그로 저장하고, Alloy 가 그 로그를 읽어 Loki 로 전송한다.
custom_logger = logging.getLogger("custom.access")
custom_logger.setLevel(logging.INFO)
if not custom_logger.handlers:                   # 모듈을 다시 불러와도 핸들러가 겹쳐 한 줄이 두 번 찍히지 않게
    custom_logger.addHandler(logging.StreamHandler(sys.stdout))
custom_logger.propagate = False                  # root 로거로 넘기지 않는다: 같은 줄이 두 번 찍히는 것을 막는다

# uvicorn 기본 액세스 로그는 끈다. 켜 두면 요청 1번에 로그가 2줄씩 남아 집계가 2배가 된다. (아래 미들웨어가 대신 기록)
logging.getLogger("uvicorn.access").disabled = True

_lock = threading.Lock()                         # [A04] 개수 확인과 추가 사이에 다른 요청이 끼어들지 못하게 한다 (한 프로세스 기준)


# ---------- [v9 DB] PostgreSQL ----------

def database_url() -> str | URL:
    """접속 주소를 정한다.
    1) DATABASE_URL 이 있으면 그대로 쓴다.
    2) POSTGRES_HOST 가 있으면 POSTGRES_* 값으로 조립한다 (비밀번호에 특수문자가 있어도 안전하다).
    3) 둘 다 없으면 로컬 개발용 SQLite 파일을 쓴다."""
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    host = os.environ.get("POSTGRES_HOST")
    if host:
        return URL.create(
            "postgresql+psycopg",
            username=os.environ.get("POSTGRES_USER", "todo"),
            password=os.environ.get("POSTGRES_PASSWORD"),
            host=host,
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            database=os.environ.get("POSTGRES_DB", "todo"),
        )
    return f"sqlite:///{BASE_DIR / 'todo.db'}"


def make_engine() -> Engine:
    url = make_url(database_url())
    options = {"pool_pre_ping": True,            # 오래 놀던 연결이 끊겼으면 쓰기 전에 알아채고 다시 연결한다
               "hide_parameters": True}          # [A09] DB 오류 로그에 제목 같은 값이 남지 않게 한다
    if url.get_backend_name() == "sqlite":
        options["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **options)


engine = make_engine()
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class TodoRow(Base):                             # 표 todos 의 한 행
    __tablename__ = "todos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    completed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    due_date: Mapped[date | None] = mapped_column(Date)                       # 마감일. 없으면 NULL
    priority: Mapped[str] = mapped_column(String(6), default="normal", server_default="normal")
    __table_args__ = (CheckConstraint("priority IN ('high', 'normal', 'low')", name="ck_todos_priority"),)


def init_db(retries: int = 30, delay: float = 1.0) -> None:
    """표를 만든다 (이미 있으면 그대로 둔다). DB 컨테이너가 아직 준비 중일 수 있어 연결될 때까지 기다린다."""
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            if attempt == retries:
                raise
            logger.warning("DB 연결 대기 중 | %s/%s", attempt, retries)
            time.sleep(delay)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()                                    # 앱이 시작할 때 표를 준비한다
    yield
    engine.dispose()                             # 끝날 때 DB 연결을 모두 닫는다


# [A05] 운영에서는 API 문서(/docs)를 기본으로 닫아 둔다. 필요할 때만 ENABLE_DOCS=1 로 연다.
DOCS_ON = os.environ.get("ENABLE_DOCS") == "1"
app = FastAPI(
    title="To-Do List API",
    version=VERSION,
    docs_url="/docs" if DOCS_ON else None,
    redoc_url="/redoc" if DOCS_ON else None,
    openapi_url="/openapi.json" if DOCS_ON else None,
    lifespan=lifespan,
)

# ← 추가: Prometheus 메트릭 엔드포인트(/metrics). 요청 수·응답 시간 등을 자동으로 수집
Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)

# [v6 관측] 업무 지표: 요청 수 같은 일반 지표와 달리 "무슨 일이 몇 번 있었는지"를 앱이 직접 센다.
OPERATIONS = Counter("todo_operations", "성공한 변경 작업 수", ["operation"])
AUTH_FAILURES = Counter("todo_auth_failures", "API 키 인증 실패 수")
LIMIT_REJECTIONS = Counter("todo_limit_rejections", "항목 수 상한 때문에 거절한 추가 요청 수")
for _operation in ("create", "update", "delete"):
    OPERATIONS.labels(_operation)    # 처음부터 값 0 으로 존재시킨다: 첫 요청부터 rate() 에 잡힌다
Info("todo_build", "빌드 정보").info({"version": VERSION})

# 오류 응답을 API 문서에 명시한다 (HTTPException 이 던지는 상태 코드).
# 정적 분석 도구가 읽을 수 있도록 ** 병합 없이 경로별로 리터럴 딕셔너리를 따로 두고,
# 여러 번 쓰이는 설명 문구는 상수로 한 번만 적는다.
DESC_UNAUTHORIZED = "API 키가 없거나 올바르지 않음"
DESC_STORE_ERROR = "저장된 데이터를 읽을 수 없음"
DETAIL_STORE_ERROR = "저장된 데이터를 읽을 수 없습니다"

RESPONSES_READ = {
    401: {"description": DESC_UNAUTHORIZED},
    500: {"description": DESC_STORE_ERROR},
}
RESPONSES_CREATE = {
    401: {"description": DESC_UNAUTHORIZED},
    409: {"description": "할 일 개수 한도 초과"},
    500: {"description": DESC_STORE_ERROR},
}
RESPONSES_CHANGE = {
    401: {"description": DESC_UNAUTHORIZED},
    404: {"description": "To-Do item not found"},
    500: {"description": DESC_STORE_ERROR},
}


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def require_api_key(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> None:
    """[A01/A07] 환경변수 TODO_API_KEY 가 설정돼 있으면 모든 /todos 요청에 X-API-Key 헤더를 요구한다.
    설정하지 않으면 예전처럼 열려 있다 (기존 배포가 깨지지 않도록)."""
    expected = os.environ.get("TODO_API_KEY", "")
    if not expected:
        return
    if x_api_key is None or not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        AUTH_FAILURES.inc()
        logger.warning("auth failed | method=%s | ip=%s", request.method, client_ip(request))
        raise HTTPException(401, "유효한 API 키가 필요합니다", headers={"WWW-Authenticate": "ApiKey"})


AUTH = [Depends(require_api_key)]


class TodoIn(BaseModel):                         # 클라이언트가 보내는 데이터 (id 없음)
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)      # [A04] 길이 제한
    completed: bool = False
    due_date: str = ""                           # 마감일 "YYYY-MM-DD", 없으면 빈 문자열
    priority: Literal["high", "normal", "low"] = "normal"

    @field_validator("due_date")
    @classmethod
    def check_due_date(cls, value: str) -> str:  # [A04] 형식이 틀린 날짜는 저장하지 않는다
        if value:
            if not DATE_FORMAT.fullmatch(value):
                raise ValueError("due_date 는 YYYY-MM-DD 형식이어야 합니다")
            try:
                date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError("존재하지 않는 날짜입니다") from exc
        return value


class TodoItem(TodoIn):                          # 서버가 돌려주는 데이터 (id 있음)
    id: int


def row_values(payload: TodoIn) -> dict:
    """요청 데이터를 표의 열 값으로 바꾼다. 마감일 문자열은 DATE 로, 빈 문자열은 NULL 로."""
    values = payload.model_dump()
    values["due_date"] = date.fromisoformat(values["due_date"]) if values["due_date"] else None
    return values


def to_item(row: TodoRow) -> TodoItem:
    return TodoItem(id=row.id, title=row.title, description=row.description, completed=row.completed,
                    due_date=row.due_date.isoformat() if row.due_date else "", priority=row.priority)


def get_db():
    with SessionLocal() as db:                   # 요청마다 세션을 열고, 끝나면 닫는다
        yield db


DbSession = Annotated[Session, Depends(get_db)]


def get_row_or_404(db: Session, todo_id: int) -> TodoRow:
    row = db.get(TodoRow, todo_id) if 0 < todo_id <= MAX_ID else None   # 범위 밖의 id 는 DB 에 묻지 않는다
    if row is None:
        raise HTTPException(404, "To-Do item not found")
    return row


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    # [A09] 원인은 기록하되, 값(제목 등)은 기록하지 않는다 (hide_parameters). 사용자에게는 내부 내용을 알리지 않는다.
    logger.error("DB 오류 | %s %s | %s", request.method, request.url.path, type(exc).__name__, exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": DETAIL_STORE_ERROR})


class TodoCollector(Collector):
    """[v6 관측] Prometheus 가 수집(scrape)할 때마다 DB 를 읽어 할 일의 현재 상태를 지표로 내보낸다.
    값을 따로 갱신하지 않아서 실제 데이터와 어긋날 일이 없다."""

    def collect(self):
        readable = GaugeMetricFamily("todo_store_readable", "저장소(DB)를 읽을 수 있으면 1, 읽을 수 없으면 0")
        try:
            with SessionLocal() as db:
                rows = db.execute(select(TodoRow.completed, TodoRow.due_date, TodoRow.priority)).all()
        except SQLAlchemyError:
            readable.add_metric([], 0)           # DB 가 안 돼도 /metrics 는 응답해야 알림이 울린다
            yield readable
            return

        today = date.today()
        states = {"active": 0, "overdue": 0, "completed": 0}
        open_by_priority = {"high": 0, "normal": 0, "low": 0}
        for completed, due_date, priority in rows:
            if completed:
                states["completed"] += 1
                continue
            open_by_priority[priority] += 1
            is_overdue = due_date is not None and due_date < today
            states["overdue" if is_overdue else "active"] += 1

        readable.add_metric([], 1)
        items = GaugeMetricFamily("todo_items", "상태별 할 일 개수", labels=["state"])
        for state, count in states.items():
            items.add_metric([state], count)
        priorities = GaugeMetricFamily("todo_open_items", "우선순위별 미완료 할 일 개수", labels=["priority"])
        for priority, count in open_by_priority.items():
            priorities.add_metric([priority], count)
        capacity = GaugeMetricFamily("todo_capacity_ratio", "할 일 개수 / 상한(MAX_TODOS)")
        capacity.add_metric([], len(rows) / MAX_TODOS)
        yield readable
        yield items
        yield priorities
        yield capacity


REGISTRY.register(TodoCollector())


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"      # [A05] 브라우저가 타입을 추측하지 못하게
    response.headers["X-Frame-Options"] = "DENY"                # 다른 사이트의 iframe 에 끼워 넣기 금지
    response.headers["Referrer-Policy"] = "no-referrer"
    path = request.url.path
    if path.startswith("/todos"):
        response.headers["Cache-Control"] = "no-store"          # 할 일 데이터는 캐시하지 않는다
    elif path.startswith("/static"):
        response.headers["Cache-Control"] = "no-cache"          # 배포 후 항상 새 파일인지 확인한다
    return response


@app.middleware("http")                          # [v7.1 Loki] 모든 요청을 한 줄씩 기록한다. 가장 늦게 등록 = 가장 바깥쪽
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    duration = time.perf_counter() - start
    client = request.client.host if request.client else "-"
    # 형식: IP - "METHOD PATH HTTP/1.1" 상태코드 응답시간  → Loki 의 LogQL 이 이 형식으로 파싱한다
    custom_logger.info(
        f'{client} - "{request.method} {request.url.path} HTTP/1.1" '
        f'{response.status_code} {duration:.3f}s'
    )
    return response


@app.get("/todos", dependencies=AUTH, responses=RESPONSES_READ,
         response_model=list[TodoItem])                                        # 목록 조회
def get_todos(db: DbSession) -> list[TodoItem]:
    return [to_item(row) for row in db.scalars(select(TodoRow).order_by(TodoRow.id))]


@app.post("/todos", status_code=201, dependencies=AUTH,
          responses=RESPONSES_CREATE)                                         # 추가 — id 는 DB 가 매긴다
def create_todo(payload: TodoIn, request: Request, db: DbSession) -> TodoItem:
    with _lock:
        if db.scalar(select(func.count()).select_from(TodoRow)) >= MAX_TODOS:
            LIMIT_REJECTIONS.inc()
            raise HTTPException(409, f"할 일은 최대 {MAX_TODOS}개까지 만들 수 있습니다")
        row = TodoRow(**row_values(payload))
        db.add(row)
        db.commit()
    OPERATIONS.labels("create").inc()
    logger.info("create | id=%s | ip=%s", row.id, client_ip(request))     # [A09] 제목은 기록하지 않는다
    return to_item(row)


@app.put("/todos/{todo_id}", dependencies=AUTH,
         responses=RESPONSES_CHANGE)                                          # 수정
def update_todo(todo_id: int, payload: TodoIn, request: Request, db: DbSession) -> TodoItem:
    row = get_row_or_404(db, todo_id)
    for column, value in row_values(payload).items():
        setattr(row, column, value)
    db.commit()
    OPERATIONS.labels("update").inc()
    logger.info("update | id=%s | ip=%s", todo_id, client_ip(request))
    return to_item(row)


@app.delete("/todos/{todo_id}", status_code=204, dependencies=AUTH,
            responses=RESPONSES_CHANGE)                                       # 삭제
def delete_todo(todo_id: int, request: Request, db: DbSession) -> None:
    db.delete(get_row_or_404(db, todo_id))
    db.commit()
    OPERATIONS.labels("delete").inc()
    logger.info("delete | id=%s | ip=%s", todo_id, client_ip(request))


@app.get("/health", include_in_schema=False)     # Docker HEALTHCHECK 와 모니터링용 (인증 없음, 데이터 없음)
def health() -> dict:
    return {"status": "ok", "version": VERSION}


@app.get("/version", include_in_schema=False)    # 화면 하단 버전 표시용
def get_version() -> dict:
    return {"version": VERSION}


@app.get("/", include_in_schema=False)           # 화면 서빙
def read_root() -> FileResponse:
    return FileResponse(INDEX_FILE, media_type="text/html",
                        headers={"Content-Security-Policy": CSP, "Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")
