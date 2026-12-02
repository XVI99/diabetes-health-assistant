"""Fetch and verify official Tesseract fast weights; never process user documents."""

import hashlib
import json
from pathlib import Path

import httpx

from diabetes_platform.core.config import Settings

WEIGHTS = {
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    "chi_sim": "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730",
}


def main():
    settings = Settings()
    root = Path(settings.pdf_tessdata_dir)
    root.mkdir(parents=True, exist_ok=True)
    manifest = []
    with httpx.Client(timeout=60, follow_redirects=True, trust_env=False) as client:
        for language in settings.pdf_ocr_languages.split("+"):
            if language not in WEIGHTS:
                raise SystemExit(
                    "此下载器仅提供已校验的eng和chi_sim权重；其他语言请人工配置"
                )
            path = root / f"{language}.traineddata"
            url = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/{language}.traineddata"
            content = (
                path.read_bytes()
                if path.exists()
                else client.get(url).raise_for_status().content
            )
            digest = hashlib.sha256(content).hexdigest()
            if digest != WEIGHTS[language]:
                raise SystemExit("OCR权重SHA-256不匹配，拒绝安装或覆盖，请核对官方变更")
            if not path.exists():
                with path.open("xb") as stream:
                    stream.write(content)
            manifest.append(
                {
                    "language": language,
                    "source": url,
                    "sha256": digest,
                    "bytes": len(content),
                }
            )
    (root / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"status": "verified", "languages": [row["language"] for row in manifest]}
        )
    )


if __name__ == "__main__":
    main()
