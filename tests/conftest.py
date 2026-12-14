import os
import tempfile

# 테스트는 가짜 모델로 돌므로 LangSmith 로 trace 를 보내지 않는다 (.env 보다 먼저 정해 둠)
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
# 개발자 PC 의 로컬 매장 위치(data/private/store_location.json)가 테스트에 섞이지 않게
os.environ["STORE_LOCATION_PATH"] = os.path.join(tempfile.mkdtemp(), "store_location.json")
os.environ.pop("STORE_REGION", None)
# 기능 1 의 매출 데이터가 바뀌어도 테스트가 흔들리지 않게 기본은 '매출 데이터 없음'. 필요한 테스트만 지정
os.environ["SALES_DATA_PATH"] = os.path.join(tempfile.mkdtemp(), "no_sales.csv")
