import os

# 테스트는 가짜 모델로 돌므로 LangSmith 로 trace 를 보내지 않는다 (.env 보다 먼저 정해 둠)
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
