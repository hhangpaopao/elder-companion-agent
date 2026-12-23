"""本地启动入口：.\.venv\Scripts\python.exe main.py

等价于 python -m elder_agent.api.server，端口默认 8100。
可用 --host / --port 覆盖，如 main.py --port 8101。
"""
from elder_agent.api.server import main

if __name__ == "__main__":
    main()
