import os
import tempfile

# 테스트는 가짜 모델로 돌므로 LangSmith 로 trace 를 보내지 않는다 (.env 보다 먼저 정해 둠)
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
# 개발자 PC 의 로컬 매장 위치(data/private/store_location.json)가 테스트에 섞이지 않게
os.environ["STORE_LOCATION_PATH"] = os.path.join(tempfile.mkdtemp(), "store_location.json")
os.environ.pop("STORE_REGION", None)
# 개발자 PC 의 사장님 말 기억(data/private/owner_notes.json)도 섞이지 않게
os.environ["OWNER_NOTES_PATH"] = os.path.join(tempfile.mkdtemp(), "owner_notes.json")
# 기능 1 의 매출 데이터가 바뀌어도 테스트가 흔들리지 않게 기본은 '매출 데이터 없음'. 필요한 테스트만 지정
os.environ["SALES_DATA_PATH"] = os.path.join(tempfile.mkdtemp(), "no_sales.csv")
# 검색 캐시·사용량 기록·스냅샷이 실제 데이터 폴더를 건드리거나 테스트 결과에 섞이지 않게
os.environ["SEARCH_CACHE"] = "off"  # 테스트끼리 결과가 섞이지 않게. 캐시 테스트만 켠다
os.environ["SEARCH_CACHE_DIR"] = tempfile.mkdtemp()
os.environ["SEARCH_SNAPSHOT_DIR"] = tempfile.mkdtemp()
os.environ["SEARCH_USAGE_LOG"] = os.path.join(tempfile.mkdtemp(), "search_usage.jsonl")
# 승인 후 만든 발주서·근무표 공지가 실제 runs/ 폴더에 쌓이지 않게 (필요한 테스트는 따로 지정)
os.environ["ORDER_DRAFTS_DIR"] = tempfile.mkdtemp()
os.environ["SHIFT_SCHEDULER_STATE_DIR"] = tempfile.mkdtemp()
