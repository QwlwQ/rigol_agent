#!/usr/bin/env python3
import argparse
import json
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from perception.component_locator import ComponentLocator
from perception.vlm_client import Qwen3VLClient, VisionClientError
from scripts.vision.perception_output import save_perception_result, single_result_path

def main():
    parser=argparse.ArgumentParser(description="Qwen3-VL 示波器屏幕 ROI 组件定位 MVP")
    parser.add_argument("--image", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--state", choices=["any", "on", "off"], default="any")
    parser.add_argument("--context", default="")
    parser.add_argument("--output", type=Path, help="指定结果 JSON 路径，默认按运行时间创建目录")
    args=parser.parse_args()
    client=Qwen3VLClient(); start=time.perf_counter()
    try:
        result=ComponentLocator(client).locate(args.image,args.target,state=args.state,context=args.context)
        elapsed_ms=round((time.perf_counter()-start)*1000,2)
        payload=result.model_dump(mode="json"); payload["inference_ms"]=elapsed_ms; payload["image"] = str(Path(args.image))
        payload["requested_state"] = args.state
        output = single_result_path(args.output, "locate", "locate_result.json")
        save_perception_result(args.image, result.candidates, output, payload)
        print(json.dumps(payload,ensure_ascii=False,indent=2))
    except VisionClientError as exc:
        print(f"定位失败：{exc}"); raise SystemExit(2)
    finally: client.close()
if __name__ == "__main__": main()
