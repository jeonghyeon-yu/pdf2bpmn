"""
ProcessGPT Agent Server 실행 모듈
"""

import asyncio
import logging
from dotenv import load_dotenv
from processgpt_agent_sdk.processgpt_agent_framework import ProcessGPTAgentServer

from .executor import PDF2BPMNExecutor

# 로깅 설정
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


async def run_server():
    """
    ProcessGPT Agent Server 실행
    """
    # 환경 변수 로드
    load_dotenv()
    
    print("=" * 60)
    print("🚀 PDF2BPMN Agent Server 시작")
    print("=" * 60)
    
    # Executor 생성
    executor = PDF2BPMNExecutor()
    
    # 서버 생성 및 실행
    server = ProcessGPTAgentServer(
        agent_executor=executor,
        agent_type="pdf2bpmn",
    )
    
    # 폴링 간격 설정 (5초)
    server.polling_interval = 5
    
    print("\n📡 서버가 todolist를 폴링하기 시작합니다...")
    print("   (Ctrl+C로 종료)\n")
    
    await server.run()


def main():
    """
    메인 실행 함수
    """
    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        print("\n\n👋 서버를 종료합니다...")
    except Exception as e:
        print(f"\n❌ 오류 발생: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()

