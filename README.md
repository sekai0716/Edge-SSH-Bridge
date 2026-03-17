# SmartThings Edge SSH Bridge

SmartThings Edge 드라이버가 LAN에서 HTTP 요청을 보내면, 이 브리지가 대상 장비에 SSH로 접속해 명령을 실행하고 결과를 JSON으로 반환합니다.

## 주요 기능

- `GET /api/forward`, `POST /api/forward` 지원
- `server`, `port`, `id`, `password`, `command`를 받아 SSH 명령 실행
- 같은 접속 정보에 대한 SSH 연결 재사용
- 60초 주기의 유휴 세션 정리
- `/data/known_hosts`에 TOFU 방식으로 호스트 키 저장
- 기본 리슨 포트 `8099`

## 사용 용도

SmartThings Edge 드라이버에서 직접 SSH 클라이언트를 구현하지 않고, NAS 또는 Docker 호스트에 이 브리지를 띄운 뒤 `/api/forward`를 호출하는 방식으로 사용합니다.

## 빠른 배포

### Docker Compose

저장소를 받은 뒤 아래 명령으로 실행합니다.

```bash
docker compose up -d --build
```

중지:

```bash
docker compose down
```

기본 `docker-compose.yml`은 아래 포트를 사용합니다.

- 외부 포트: `8099`
- 내부 포트: `8099`
- 컨테이너 실행 사용자: `root (0:0)`

기본 데이터 볼륨은 아래와 같습니다.

```text
/volume1/docker/edgesshbridge/data:/data
```

시놀로지 NAS가 아니라면 환경에 맞게 볼륨 경로만 수정하면 됩니다.

이 이미지는 시놀로지의 바인드 마운트 권한 문제를 피하기 위해 기본적으로 `root` 권한으로 실행됩니다. 따라서 `/data/known_hosts`를 별도 권한 조정 없이 바로 생성할 수 있습니다.

### Synology Container Manager

1. DSM에서 `Container Manager`를 엽니다.
2. `프로젝트`를 선택합니다.
3. 새 프로젝트를 생성합니다.
4. 이 저장소의 `docker-compose.yml`을 사용해 배포합니다.
5. 배포 후 `8099` 포트로 접근 가능한지 확인합니다.

## API

기본 주소:

```text
http://HOST_IP:8099
```

### GET `/api/forward`

쿼리 파라미터:

- `server`
- `port` 기본값 `22`
- `id`
- `password`
- `command`
- `timeout_seconds` 선택값, 기본 `30`

예시:

```bash
curl "http://HOST_IP:8099/api/forward?server=192.168.0.10&port=22&id=user&password=secret&command=uptime"
```

### POST `/api/forward`

예시:

```bash
curl \
  --request POST \
  --header "Content-Type: application/json" \
  --data '{"server":"192.168.0.10","port":22,"id":"user","password":"secret","command":"uptime"}' \
  http://HOST_IP:8099/api/forward
```

성공 응답 예시:

```json
{
  "ok": true,
  "stdout": "result\n",
  "stderr": "",
  "exit_code": 0,
  "session_reused": true,
  "duration_ms": 84
}
```

실패 응답 예시:

```json
{
  "ok": false,
  "error_type": "auth_failed",
  "error": "SSH authentication failed",
  "duration_ms": 42
}
```

## 동작 방식

- 세션 키 기준: `server + port + id + password`
- 요청 시 세션이 살아 있으면 그대로 재사용
- 세션이 없거나 연결이 끊어졌으면 새로 연결
- 명령은 매 요청마다 별도 `exec`로 실행
- 지속 shell 상태는 유지하지 않음
- 60초마다 백그라운드 cleanup이 유휴 세션만 정리

## 환경 변수

- `HOST`: 기본 `0.0.0.0`
- `PORT`: 기본 `8099`
- `KNOWN_HOSTS_PATH`: 기본 `/data/known_hosts`
- `DEFAULT_COMMAND_TIMEOUT_SECONDS`: 기본 `30`
- `CONNECT_TIMEOUT_SECONDS`: 기본 `10`
- `CLEANUP_INTERVAL_SECONDS`: 기본 `60`
- `SESSION_IDLE_SECONDS`: 기본 `60`

특별한 요구가 없으면 기본값 그대로 사용하면 됩니다.

## 보안 및 운영 주의사항

- `GET` 방식은 호환성을 위해 지원하지만, 비밀번호가 URL에 포함되므로 실제 운영은 `POST` 사용을 권장합니다.
- 호스트 키는 첫 접속 시 `/data/known_hosts`에 저장됩니다.
- `/data/known_hosts`가 쓰기 불가인 환경에서는 컨테이너가 시작 실패하지 않도록 자동으로 `/tmp/known_hosts`를 사용합니다.
- 이후 같은 서버의 호스트 키가 바뀌면 연결이 거부됩니다.
- SmartThings 허브 또는 호출 클라이언트가 이 브리지의 `8099` 포트에 접근할 수 있어야 합니다.
- 방화벽을 사용하는 경우 `8099` 포트를 허용해야 합니다.

## 포함 파일

- `app/`: FastAPI 애플리케이션
- `Dockerfile`: 컨테이너 이미지 빌드 정의
- `docker-compose.yml`: 배포용 Compose 파일
- `requirements.txt`: Python 의존성 목록
