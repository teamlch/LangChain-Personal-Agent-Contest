# metasearch2 (Rust 메타검색 엔진)

**선택 사항.** 기능 2(event_scout)의 기본 검색은 네이버 공식 API 이고, Google 결과도 원할 때만 이 서버를 띄운다.
 `config.toml` 에서 Bing·Brave 는 끄고 Google 결과만 JSON 으로 받는다.

- 저장소: https://github.com/mat-1/metasearch2 (라이선스 CC0, Redis 등 외부 의존성 없음)
- 고른 이유: 조사한 Rust 메타검색 엔진 중 Google 을 지원하면서 활발히 관리되고(2026-09 커밋),
  JSON API 가 있고, 가볍다. Naver·Daum 엔진은 어떤 Rust 엔진에도 없어서 공식 API 로 붙였다.

## 실행

Docker 가 있으면:

```bash
docker compose -f infra/metasearch/compose.yml up -d --build
```

Rust(cargo)가 있으면:

```bash
cargo install metasearch
```

```bash
metasearch infra/metasearch/config.toml
```

확인:

```bash
curl 'http://localhost:28019/search?q=%EC%83%81%EC%95%94%EB%8F%99+%EC%B6%95%EC%A0%9C&format=json'
```

`.env` 에 `METASEARCH_URL=http://localhost:28019` 를 넣으면 에이전트가 사용한다. 비워두면 건너뛴다.

## 알아둘 점

- JSON 은 `config.toml` 맨 위의 `api = true` 가 있어야 켜진다 (없으면 403).
- JSON 형태가 "안정적이지 않다"고 업스트림이 밝혔다. 파서(`search/metasearch.py`)는 방어적으로 짰고,
  형태가 바뀌면 `tests/event_scout/test_search.py` 의 예시 응답을 갱신한다.
- Google 엔진은 언어 파라미터를 붙이지 않는다 → 검색어를 한국어로 쓴다.
- Google 은 자동화 요청을 차단할 수 있다. 차단되면 네이버 결과로 계속 동작한다.
  요청 빈도를 낮게 유지하고(일일 스캔 위주), 차단 우회는 하지 않는다.
