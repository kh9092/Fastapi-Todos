# To-Do List (FastAPI) 

## 버전 기록

| 버전 | 날짜 | 내용 |
|---|---|---|
| [v1.1.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v1.1.0) | 2026-09-17 | 마감일, 검색, 필터 |
| [v2.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v2.0.0) | 2026-09-17 | 과제 제출 버전 |
| [v3.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v3.0.0) | 2026-09-30 | 우선순위 색 표시, 단위 테스트 17개 |
| [v4.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v4.0.0) | 2026-10-05 | 화면 리디자인, 달성률 바, 수정 창 |
| [v5.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v5.0.0) | 2026-10-10 | OWASP Top 10(2021) 점검 반영: API 키 인증, 입력 제한, 보안 헤더·CSP, 의존성 버전 고정, 감사 로그 |
| [v6.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v6.0.0) | 2026-11-02 | 관측 가능성: 앱 고유 지표, 알림 규칙 7개, Grafana 대시보드를 코드로 관리 |
| [v7.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v7.0.0) | 2026-11-10 | 부하 테스트로 찾은 병목을 읽기 캐시로 개선하고 다시 측정 |
| [v8.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v8.0.0) | 배포한 날짜 | 로그 수집: 요청 로그를 Alloy가 읽어 Loki에 저장하고 Grafana에서 조회 |
<<<<<<< HEAD
| [v9.0.0](https://github.com/kh9092/Fastapi-Todos/releases/tag/v9.0.0) | 배포한 날짜 | 저장소를 JSON 파일에서 PostgreSQL로 전환: 서버를 다시 만들어도 데이터가 남음 |
=======
>>>>>>> 219b9c7c92233cb0bc115a508fb7eaa506102577
## 구조

```
개발자 → GitHub → Jenkins → pytest · SonarQube(Quality Gate) → Docker 이미지 빌드 → Docker Hub → 서버 배포
                                                            (앞 단계가 실패하면 뒤 단계는 실행되지 않음)

앱(/metrics) ← Prometheus(15초마다 수집) → 알림 규칙 → Grafana 대시보드
JMeter(가상 사용자) → 앱 → InfluxDB(5초마다 전송) → Grafana
```

| 폴더·파일 | 내용 |
|---|---|
| `fastapi-app/` | 앱 코드, 단위·통합 테스트, Dockerfile |
| `docker-compose.yml` | 앱, PostgreSQL, SonarQube, Prometheus, Grafana, node-exporter, cAdvisor, InfluxDB (JMeter는 `loadtest` 프로파일) |
| `prometheus/` | 수집 설정, 알림 규칙 7개와 규칙 단위 테스트 |
| `grafana/` | 대시보드 JSON (서버가 시작될 때 자동으로 읽힘) |
| `jmeter/` | 부하 테스트 계획과 실행 이미지 |
| `owasp_report.md` | OWASP Top 10(2021) 기준 점검 보고서 |

## 기술 선택과 이유

- **저장 방식(v9)**: PostgreSQL(SQLAlchemy). 표 `todos`에 NOT NULL, 기본값, `priority` 제약(CHECK)을 두고 id는 DB가 매깁니다. 데이터는 `postgres-data` 볼륨에 저장되어 앱이나 DB 컨테이너를 다시 만들어도 남습니다.
- **캐시 제거(v9)**: v7의 읽기 캐시는 "파일이 바뀌었는지"를 기준으로 했기 때문에 DB에서는 쓸 수 없어 제거했습니다. 지금은 매 요청이 DB를 조회합니다(v7 기록은 Release에 있음). 필요하면 ETag나 버전 번호 방식으로 다시 설계할 수 있습니다.
- **인증**: 환경 변수 `TODO_API_KEY`가 설정됐을 때만 켜지고, 기본은 기존처럼 열려 있습니다.
- **정적 분석 기준**: SonarQube Quality Gate(새 코드의 이슈 0건, 커버리지 80% 이상)를 통과해야 배포됩니다.

## 검증

| 항목 | 결과 |
|---|---|
| 단위 테스트 | 82개 통과 (SQLite와 실제 PostgreSQL 16, 양쪽에서 같은 테스트), `main.py` 커버리지 100% |
| 통합 테스트 | 8개 (실제 서버에 요청) |
| 알림 규칙 | `promtool` 단위 테스트 9개 시나리오, 규칙을 일부러 망가뜨려 테스트가 잡아내는지 확인 |
| 데이터 유지 | 서버 프로세스를 끄고 새로 시작해도 항목과 id 번호가 그대로 이어짐 (PostgreSQL) |
| 항목 상한 | 505번 추가하면 500번 성공(201), 5번 거절(409) |


## 문제를 해결한 기록

- **SonarQube Quality Gate 시간 초과**: 분석은 성공했는데 결과가 오지 않았습니다. 서버 처리와 웹훅 등록을 로그로 하나씩 제외하고, 컨테이너에서 서버로의 접속이 방화벽(학교 대역만 허용)에 막힌 것을 찾아 컨테이너 대역을 허용해 해결했습니다.
- **컨테이너가 시작하자마자 종료**: 코드에 추가한 라이브러리가 운영 이미지의 의존성 파일에 없었습니다. 운영용과 테스트용 두 파일을 모두 고쳤습니다.
- **그래프가 0.09와 0.11 사이를 규칙적으로 오가던 현상**: 수집 주기(15초)와 헬스체크 주기(30초)가 합쳐진 값과 `rate()` 계산 방식 때문임을 계산하고 재현해 확인했습니다.

## 실행

```bash
git clone https://github.com/kh9092/Fastapi-Todos.git
cd Fastapi-Todos
docker compose up -d fastapi-app        # 앱 + PostgreSQL: http://localhost:5001
docker compose up -d                    # 전체 스택 (SonarQube, Prometheus, Grafana 등)
```

부하 테스트: `docker compose --profile loadtest run --rm jmeter` (실행 전 `jmeter/report`와 `jmeter/results.jtl`을 지웁니다)

DB 비밀번호는 저장소에 올리지 않는 `.env` 파일에 `POSTGRES_PASSWORD=...`로 둡니다. 없으면 개발용 기본값이 쓰이니 서버에서는 꼭 설정하고, DB가 처음 만들어질 때만 적용되므로 **처음 실행하기 전에** 정하세요.


## 화면
<img width="1225" height="752" alt="image" src="https://github.com/user-attachments/assets/c53fe49e-92a5-46c3-9321-a9424e5415c7" />
<img width="1656" height="901" alt="image" src="https://github.com/user-attachments/assets/ba7c217d-5a97-4bdd-8135-71c9b8602814" />
<img width="1680" height="902" alt="image" src="https://github.com/user-attachments/assets/b85f59c9-8aae-4ed6-afca-fd67d415907e" />


