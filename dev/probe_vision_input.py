"""探针：当前主模型端点接不接受 image_url 输入（且真的看得到图）。

背景：要把主对话做成「思考 + 多模态统一」，前提是当前模型路由支持 `image_url`。
默认读取 `ModelConfig.from_env()`（支持 magpie / bailian / deepseek / xfyun / custom），
也可用 `--model` / `--base-url` / `--api-key` 临时指定任意兼容端点。

判据：
  · 200 且回答里提到了图里的红/蓝内容 → 支持（可开启 LOOM_MAIN_VISION=1）
  · 400 / 报错提到 image / content   → 不支持（关闭 main_vision 或使用独立 LOOM_VISION_MODEL）
  · 200 但明显在瞎编                  → 接受但没真看（等于不支持）

跑法：./.venv/Scripts/python.exe dev/probe_vision_input.py
      ./.venv/Scripts/python.exe dev/probe_vision_input.py --model workbuddy/deepseek-v4.1-flash
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.config import ModelConfig, load_dotenv_if_present  # noqa: E402

load_dotenv_if_present()


# 用一张极小的图：纯色方块 + 明显特征（左上角红块、右下角蓝块），好判断模型有没有真看
def _make_png() -> tuple[bytes, str]:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (240, 120), (245, 245, 240))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 70, 70], fill=(220, 40, 40))       # 左上角红块
    d.rectangle([170, 50, 230, 110], fill=(40, 90, 220))  # 右下角蓝块
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), "一张 240x120 的图：左上角有一个红色方块，右下角有一个蓝色方块，其余是浅色背景"


async def main() -> int:
    from openai import AsyncOpenAI

    parser = argparse.ArgumentParser(description="探测当前主模型或指定端点是否支持 image_url 视觉输入")
    parser.add_argument("--provider", default="", help="覆盖 LOOM_DEFAULT_MODEL（magpie/bailian/deepseek/xfyun/custom）")
    parser.add_argument("--model", default="", help="覆盖模型名")
    parser.add_argument("--base-url", default="", help="覆盖 base_url")
    parser.add_argument("--api-key", default="", help="覆盖 api_key")
    args = parser.parse_args()

    cfg = ModelConfig.from_env(provider=args.provider)
    base = (args.base_url or cfg.base_url).strip()
    model = (args.model or cfg.model).strip()
    key = (args.api_key or cfg.api_key or ("loom-local" if cfg.provider == "magpie" else "")).strip()
    if not base or not model:
        print("[FAIL] 缺少 base_url 或 model 配置")
        return 1
    if not key:
        print(f"[FAIL] 供应商 {cfg.provider} 缺少 API Key")
        return 1

    png, truth = _make_png()
    b64 = base64.b64encode(png).decode("ascii")
    print(f"供应商 = {cfg.provider}  模型 = {model}  base_url = {base}\n图 = {len(png)} 字节\n真值 = {truth}\n")

    client = AsyncOpenAI(api_key=key, base_url=base, timeout=60, max_retries=0)
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "这张图里有什么？用一句话描述颜色和位置。"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }],
        "max_tokens": 160,
    }
    try:
        resp = await client.chat.completions.create(**payload)
        msg = resp.choices[0].message
        text = (getattr(msg, "content", "") or "").strip()
        used_model = getattr(resp, "model", "") or model
        print(f"[200] 实际模型：{used_model}\n回复：{text[:300]}")

        hit = ("红" in text or "red" in text.lower()) and ("蓝" in text or "blue" in text.lower())
        print("\n判定：")
        if hit:
            print("  ✅ 端点接受图片，且模型真的看到了内容（红/蓝都提到）")
            return 0
        print("  ⚠️  端点接受请求，但没答出图里的关键信息 —— 大概率没真看图（等于不支持）")
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[ERR] {type(exc).__name__}: {str(exc)[:400]}")
        low = str(exc).lower()
        if "image" in low or "content" in low or "400" in low or "支持" in low:
            print("\n判定：❌ 端点不接受图片输入（或格式不符）")
        else:
            print("\n判定：❓ 错误与图片无关，需排查其它原因")
        return 1
    finally:
        await client.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
