"""Real MinIO + two separate HTTP processes, synthetic records, no LLM calls.

--serve keeps this isolated acceptance instance alive for browser checks until Ctrl+C.
Never reads or modifies the developer's users/assessment database.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from minio import Minio
from minio.error import S3Error

from diabetes_platform.core.config import ROOT, Settings

PASSWORD = "synthetic-acceptance-only123"
WRITE = {"X-Requested-With": "diabetes-ui"}
REPORT = b"Synthetic medical report for encrypted-storage acceptance only."


@contextmanager
def temporary_key_home():
    directory = tempfile.TemporaryDirectory(prefix="diabetes-private-key-")
    try:
        yield directory.name
    finally:
        # Windows can briefly retain an SQLite handle after process termination.
        for attempt in range(10):
            try:
                directory.cleanup()
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.2)


def worker(directory, port, key_url):
    from diabetes_platform.api.app import create_app

    settings = Settings(mode="demo")
    settings.personal_db = directory / "personal.sqlite"
    settings.upload_dir = directory / "uploads"
    settings.log_dir = directory / "logs"
    settings.private_key_service_url = key_url
    settings.allowed_origins = {f"http://127.0.0.1:{port}"}
    settings.embedding_backend = "api"
    settings.embedding_model = settings.qdrant_url = settings.reranker_model = ""
    # Public PDF reviewer checks may use the configured local MinerU in --serve mode.
    # The private parser has a separate local-only implementation, never this client.
    settings.vision_model = settings.neo4j_uri = ""
    settings.graph_rag_enabled = settings.web_search_enabled = False
    settings.runtime_redis_url = settings.elasticsearch_url = ""
    settings.analytics_read_url = (
        "sqlite:///" + (directory / "analytics.sqlite").as_posix()
    )
    settings.analytics_write_url = settings.analytics_read_url
    uvicorn.run(create_app(settings), host="127.0.0.1", port=port, access_log=False)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop_owned_process(process):
    if process.poll() is None:
        if os.name == "nt":
            # Windows venv python.exe may be a launcher with an interpreter child.
            # Kill the owned tree, otherwise a decrypted-key server could outlive the verifier.
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                check=False,
                capture_output=True,
            )
        else:
            process.terminate()
        process.wait(timeout=15)


def wait_ready(url, process):
    with httpx.Client(trust_env=False, timeout=2) as client:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("验收进程提前退出，请检查专用日志")
            try:
                if client.get(url + "/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise RuntimeError("验收进程启动超时")


def register(client, username):
    body = {"username": username, "password": PASSWORD}
    client.post("/api/auth/register", json=body, headers=WRITE).raise_for_status()
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    response.raise_for_status()
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}, response.json()["id"]


def validate(directory, port, key_port, keys_process, settings):
    storage = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )
    base = f"http://127.0.0.1:{port}"
    report = {
        "status": "running",
        "storage": "real_minio",
        "key_service": "separate_http_process",
        "data": "synthetic_isolated_database",
        "llm_calls": 0,
        "checks": {},
    }
    checks = report["checks"]
    with (
        httpx.Client(base_url=base, trust_env=False, timeout=20) as alice,
        httpx.Client(base_url=base, trust_env=False, timeout=20) as bob,
    ):
        ah, owner = register(alice, "privacy_alice")
        bh, _ = register(bob, "privacy_bob")
        response = alice.post(
            "/api/me/files",
            headers=ah,
            data={"consent_to_store": "true"},
            files={"file": ("synthetic.txt", REPORT)},
        )
        response.raise_for_status()
        file = response.json()["id"]
        object_key = f"{owner}/{file}.enc"
        raw = storage.get_object(settings.minio_private_bucket, object_key)
        try:
            envelope = raw.read()
        finally:
            raw.close()
            raw.release_conn()
        assert envelope.startswith(b"DHF1") and REPORT not in envelope
        checks["minio_contains_ciphertext_only"] = True
        scheme = "https" if settings.minio_secure else "http"
        with httpx.Client(trust_env=False, timeout=5) as anonymous:
            for bucket in (settings.minio_bucket, settings.minio_private_bucket):
                try:
                    storage.get_bucket_policy(bucket)
                except S3Error as error:
                    assert error.code == "NoSuchBucketPolicy"
                else:
                    raise AssertionError("验收桶仍存在桶策略")
                assert (
                    anonymous.get(
                        f"{scheme}://{settings.minio_endpoint}/{bucket}"
                    ).status_code
                    == 403
                )
            assert (
                anonymous.get(
                    f"{scheme}://{settings.minio_endpoint}/{settings.minio_private_bucket}/{object_key}"
                ).status_code
                == 403
            )
        checks["both_buckets_deny_anonymous"] = True
        response = alice.post(f"/api/me/files/{file}/content", headers=ah)
        assert response.status_code == 200 and response.content == REPORT
        assert response.headers["Cache-Control"] == "no-store"
        assert bob.post(f"/api/me/files/{file}/content", headers=bh).status_code == 404
        checks["owner_allowed_stranger_denied"] = True
        grant = alice.post(
            f"/api/me/files/{file}/grants",
            headers=ah,
            json={
                "recipient_username": "privacy_bob",
                "expires_in_minutes": 10,
                "consent": True,
            },
        )
        grant.raise_for_status()
        assert bob.post(f"/api/me/files/{file}/content", headers=bh).content == REPORT
        checks["explicit_grant_allows_recipient"] = True
        alice.delete(
            f"/api/me/files/{file}/grants/{grant.json()['id']}", headers=ah
        ).raise_for_status()
        assert bob.post(f"/api/me/files/{file}/content", headers=bh).status_code == 404
        checks["revoke_denies_next_read"] = True
        import io

        tampered = envelope[:-1] + bytes([envelope[-1] ^ 1])
        storage.put_object(
            settings.minio_private_bucket,
            object_key,
            io.BytesIO(tampered),
            len(tampered),
        )
        assert (
            alice.post(f"/api/me/files/{file}/content", headers=ah).status_code == 409
        )
        checks["tampered_minio_object_rejected"] = True
        alice.delete(f"/api/me/files/{file}", headers=ah).raise_for_status()
        try:
            storage.stat_object(settings.minio_private_bucket, object_key)
        except S3Error as error:
            assert error.code == "NoSuchKey"
        else:
            raise AssertionError("密文对象未删除")
        checks["delete_removes_current_ciphertext"] = True
        # Exercise local OCR through two actual HTTP processes and real MinIO.
        import pymupdf
        from PIL import Image, ImageDraw, ImageFont

        canvas = Image.new("RGB", (800, 1000), "white")
        draw = ImageDraw.Draw(canvas)
        font = (
            ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 32)
            if os.name == "nt"
            else ImageFont.load_default(size=32)
        )
        draw.text((60, 80), "Synthetic private PDF", fill="black", font=font)
        draw.text((60, 150), "GLU 6.2 mmol/L", fill="black", font=font)
        image_buffer = io.BytesIO()
        canvas.save(image_buffer, format="PNG")
        with pymupdf.open() as pdf:
            pdf.new_page(width=576, height=720).insert_image(
                pymupdf.Rect(0, 0, 576, 720), stream=image_buffer.getvalue()
            )
            scanned = pdf.tobytes()
        (directory / "synthetic-private-scan.pdf").write_bytes(scanned)
        response = alice.post(
            "/api/me/files",
            headers=ah,
            data={"consent_to_store": "true"},
            files={"file": ("scan.pdf", scanned, "application/pdf")},
        )
        response.raise_for_status()
        pdf_id = response.json()["id"]
        path = f"/api/me/files/{pdf_id}/parses"
        assert alice.post(path, json={"consent": False}, headers=ah).status_code == 422
        response = alice.post(path, json={"consent": True}, headers=ah)
        response.raise_for_status()
        job = response.json()
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            jobs = alice.get(path).json()["items"]
            current = next(row for row in jobs if row["id"] == job["id"])
            if current["status"] != "running":
                break
            time.sleep(0.3)
        assert current["status"] == "completed", current
        result_path = f"{path}/{job['id']}/result"
        response = alice.post(result_path, headers=ah)
        response.raise_for_status()
        result = response.json()
        assert result["provenance"]["cloud_processing"] is False
        assert "6.2" in result["pages"][0]["text"], result["pages"][0]["text"]
        checks["local_ocr_real_weights"] = True
        raw = storage.get_object(
            settings.minio_private_bucket, f"{owner}/{job['id']}.enc"
        )
        try:
            derived = raw.read()
        finally:
            raw.close()
            raw.release_conn()
        assert derived.startswith(b"DHF1") and b"6.2" not in derived
        assert b"GLU 6.2" not in (directory / "personal.sqlite").read_bytes()
        checks["derived_result_encrypted_in_minio"] = True
        assert bob.post(result_path, headers=bh).status_code == 404
        alice.delete(f"{path}/{job['id']}", headers=ah).raise_for_status()
        assert alice.post(result_path, headers=ah).status_code == 403
        assert (
            alice.post(f"/api/me/files/{pdf_id}/content", headers=ah).content == scanned
        )
        checks["parse_consent_revoked_without_revoking_owner_download"] = True
        alice.delete(f"/api/me/files/{pdf_id}", headers=ah).raise_for_status()
        # Only stop the child owned by this verifier; the regular key service is untouched.
        stop_owned_process(keys_process)
        response = alice.post(
            "/api/me/files",
            headers=ah,
            data={"consent_to_store": "true"},
            files={"file": ("failure.txt", REPORT)},
        )
        assert response.status_code == 503
        checks["missing_key_service_fails_closed"] = True
    report["status"] = "passed"
    (directory / "live-validation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-dir", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--key-url", default="")
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if args.server_dir:
        worker(args.server_dir, args.port, args.key_url)
        return
    settings = Settings()
    if not settings.minio_endpoint:
        raise SystemExit("真实MinIO未配置；请先运行configure_private_storage")
    directory = ROOT / "artifacts/private-files-upgrade" / uuid4().hex[:10]
    directory.mkdir(parents=True)
    port, key_port = free_port(), free_port()
    while port == key_port:
        key_port = free_port()
    processes = []
    handles = []
    # Master key lives outside the workspace and is never printed or inherited by web app.
    with temporary_key_home() as key_home:
        try:
            app_log = (directory / "app.log").open("wb")
            handles.append(app_log)
            app = subprocess.Popen(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-m",
                    "scripts.verify_private_files",
                    "--server-dir",
                    str(directory),
                    "--port",
                    str(port),
                    "--key-url",
                    f"http://127.0.0.1:{key_port}",
                ],
                cwd=ROOT,
                stdout=app_log,
                stderr=subprocess.STDOUT,
            )
            processes.append(app)
            wait_ready(f"http://127.0.0.1:{port}", app)
            key_log = (directory / "key-service.log").open("wb")
            handles.append(key_log)
            # Do not pass MinIO/model credentials to the key-service process.
            key_env = {
                name: value
                for name, value in os.environ.items()
                if name.upper()
                in {"SYSTEMROOT", "PATH", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA"}
            }
            command = [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "scripts.run_private_key_service",
                "--personal-db",
                str(directory / "personal.sqlite"),
                "--key-home",
                key_home,
                "--port",
                str(key_port),
                "--initialize",
            ]
            keys = subprocess.Popen(
                command, cwd=ROOT, env=key_env, stdout=key_log, stderr=subprocess.STDOUT
            )
            processes.append(keys)
            wait_ready(f"http://127.0.0.1:{key_port}", keys)
            report = validate(directory, port, key_port, keys, settings)
            print(
                json.dumps(
                    {
                        "status": report["status"],
                        "checks": len(report["checks"]),
                        "report": str(directory / "live-validation.json"),
                    }
                ),
                flush=True,
            )
            if args.serve:
                # Restart same vault after the intentional outage test, for browser acceptance.
                keys = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    env=key_env,
                    stdout=key_log,
                    stderr=subprocess.STDOUT,
                )
                processes.append(keys)
                wait_ready(f"http://127.0.0.1:{key_port}", keys)
                (directory / "browser-server.json").write_text(
                    json.dumps(
                        {
                            "url": f"http://127.0.0.1:{port}/console",
                            "app_pid": app.pid,
                            "key_pid": keys.pid,
                        }
                    ),
                    encoding="utf-8",
                )
                print(
                    f"Browser acceptance: http://127.0.0.1:{port}/console", flush=True
                )
                app.wait()
        finally:
            for process in reversed(processes):
                stop_owned_process(process)
            for handle in handles:
                handle.close()


if __name__ == "__main__":
    main()
