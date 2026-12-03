import os
import tempfile

# main 이 import 되기 전에 테스트용 DB 주소를 정한다.
# 기본은 임시 폴더의 SQLite 파일 (Jenkins 처럼 PostgreSQL 이 없는 곳에서도 돌아간다).
# DATABASE_URL 이 이미 설정돼 있으면(예: PostgreSQL) 같은 테스트를 그 DB 로 돌린다.
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp(prefix='todo-test-')}/test.db")
