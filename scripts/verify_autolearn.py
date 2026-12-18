"""Run the real gateway, worker and browser against a disposable loopback PostgreSQL."""

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

import httpx
import psycopg2
from jose import jwt
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"


def port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


@contextmanager
def postgres(folder, binaries):
    pg = folder / "pg"
    password = secrets.token_hex(32)
    pw = folder / "bootstrap.txt"
    pw.write_text(password + "\n", encoding="ascii")
    pg_port = port()
    ctl = [str(binaries / "pg_ctl"), "-D", str(pg), "-w"]
    subprocess.run(
        [
            str(binaries / "initdb"),
            "-D",
            str(pg),
            "-U",
            "pilot",
            "-A",
            "scram-sha-256",
            "--no-locale",
            "-E",
            "UTF8",
            "--pwfile",
            str(pw),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    pw.unlink()
    subprocess.run(
        ctl + ["-l", str(folder / "pg.log"), "-o", f"-h {HOST} -p {pg_port}", "start"], check=True
    )
    try:
        yield f"postgresql://pilot:{password}@{HOST}:{pg_port}/postgres"
    finally:
        subprocess.run(ctl + ["stop", "-m", "fast"], check=True)


@contextmanager
def service(folder, service_dir, command, address, env):
    log = folder / (service_dir + ".log")
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [env["VERIFY_TRAINER"] if service_dir == "mepdetect-training" else sys.executable, "-c", command],
            env=env,
            cwd=ROOT / service_dir,
            stderr=subprocess.STDOUT,
            stdout=out,
        )
        try:
            with httpx.Client(trust_env=False, timeout=2) as client:
                for _ in range(180):
                    if proc.poll() is not None:
                        raise RuntimeError(service_dir + " exited")
                    try:
                        if client.get(address + "/health").is_success:
                            break
                    except httpx.RequestError:
                        pass
                    time.sleep(0.25)
                else:
                    raise TimeoutError(service_dir)
            yield
        except Exception:
            content = log.read_text(encoding="utf8", errors="replace")
            print(content[-3000:].replace(env["DATABASE_URL"], "[database]"))
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=15)


def verify(folder, env, base, browser_path, screenshot):
    import bcrypt
    password = secrets.token_hex(24)
    digest = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    with psycopg2.connect(env["DATABASE_URL"]) as db, db.cursor() as cur:
        for idx, role in enumerate(("ADMIN", "FREE", "ADMIN")):
            cur.execute(
                "INSERT INTO users(email,role,is_active,auth_provider,email_verified,hashed_password) VALUES (%s,%s,true,'local',true,%s)",
                (role.lower() + str(idx) + "@example.com", role, digest),
            )
        cur.execute("SELECT email FROM users ORDER BY id")
        admin, free, other = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT count(*) FROM models")
        assert cur.fetchone()[0] == 0

    def token(email, kind="access"):
        return jwt.encode(
            {"sub": email, "type": kind, "exp": int(time.time()) + 300},
            env["JWT_SECRET_KEY"],
            algorithm="HS256",
        )

    with httpx.Client(base_url=base, trust_env=False) as client:
        path = "/admin/autolearn/state?project=default"
        assert client.get(path).status_code in (401, 403)
        assert client.get(path, headers={"Authorization": "Bearer " + token(free)}).status_code == 403
        assert (
            client.get(path, headers={"Authorization": "Bearer " + token(admin, "refresh")}).status_code
            == 401
        )
        assert (
            client.get(env["TRAINING_API_URL"] + "/api/autolearn/state?project=default").status_code
            == 401
        )
        assert (
            client.get(
                path + "&tenant=2", headers={"Authorization": "Bearer " + token(admin)}
            ).status_code
            == 422
        )
        print("Gateway denied unauthenticated, free, refresh, direct and tenant override requests")
        from autolearn.demo import drawing, CLASSES

        pdf = folder / "pilot.pdf"
        pdf.write_bytes(drawing())
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=str(browser_path), headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.route(
                "**/*",
                lambda route: (
                    route.continue_() if route.request.url.startswith(base + "/") else route.abort()
                ),
            )
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/login.html")
            page.locator("#loginForm input[name=email]").fill(admin)
            page.locator("#loginForm input[name=password]").fill(password)
            page.locator("#loginForm button").click()
            page.wait_for_url(base+"/dashboard", timeout=10000)
            page.goto(base + "/admin.html")
            page.locator(".al-nav").click()
            try:
                page.locator("#al-toggle").click()
                expect(page.locator("#al-toggle")).to_have_text("Turn learning off")
                page.locator("#section-autolearn details").nth(1).locator("summary").click()
                page.locator("#al-taxonomy textarea").fill("\n".join(CLASSES))
                page.locator("#al-taxonomy button").click()
                expect(page.locator("#al-review option")).to_have_count(2)
                page.locator("#al-import input[type=file]").set_input_files(pdf)
                page.locator("#al-import input[type=checkbox]").check()
                page.locator("#al-import button").click()
                expect(page.locator("#al-gallery article")).to_have_count(2, timeout=50000)
                page.locator("#al-gallery input").first.check()
                page.locator("#al-review [value=APPROVED]").click()
                expect(page.locator("#al-gallery")).to_contain_text("APPROVED")
                page.locator("#al-kind").select_option("candidate")
                expect(page.locator("#al-gallery article")).to_have_count(4)
                page.wait_for_function(
                    "Array.from(document.querySelectorAll('#al-gallery img')).every(i=>i.naturalWidth>0)"
                )
                page.locator("#al-generate [name=count]").fill("2")
                page.locator("#al-generate button").click()
                expect(page.locator("#al-datasets tbody tr")).to_have_count(1, timeout=40000)
                page.wait_for_function(
                    "Array.from(document.querySelectorAll('#al-gallery img')).every(i=>i.naturalWidth>0)"
                )
                if screenshot:
                    page.locator("#al-gallery").scroll_into_view_if_needed()
                    page.screenshot(path=str(screenshot), full_page=False)
                if env["TRAINING_DEVICE"] == "0":
                    from autolearn.demo import make_corpus
                    manifest = make_corpus(folder / "evaluation", "1", "default")
                    subprocess.run([sys.executable, "-m", "autolearn.corpus", "1", "default", str(manifest)],
                                   env=env, cwd=ROOT / "mepdetect-training", check=True, stdout=subprocess.DEVNULL)
                    page.locator("#al-open button").click()
                    expect(page.locator("#al-train button")).to_be_enabled(timeout=10000)
                    page.locator("#al-train button").click()
                    expect(page.locator("#al-models tbody tr")).to_have_count(1, timeout=120000)
                    record = client.get(path, headers={"Authorization": "Bearer " + token(admin)}).json()["models"][0]
                    assert not record["active"] and not record["gate"]["eligible"]
                    assert record["training"]["gpu_peak_allocated_mb"] > 0
                    print("GPU job through dashboard verified. Synthetic candidate inactive.")
                assert not errors, errors
            except Exception:
                print(
                    errors,
                    page.locator("#al-status").text_content(),
                    page.locator("#al-jobs").text_content(),
                )
                raise
            finally:
                browser.close()
        state = client.get(
            path, headers={"Authorization": "Bearer " + token(other), "X-Tenant-ID": "1"}
        ).json()
        assert not state["drawings"] and not state["enabled"]
        print(
            "Authenticated browser imported PDF, reviewed references, displayed 4 proposals and generated 2 tiles"
        )
        print("Independent admin project remained empty")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pg-bin", type=Path, required=True)
    cli.add_argument("--browser", type=Path, required=True)
    cli.add_argument("--screenshot", type=Path)
    cli.add_argument("--cuda-python", type=Path, help="Also train a one-epoch candidate with a CUDA interpreter")
    args = cli.parse_args()
    sys.path.insert(0, str(ROOT / "mepdetect-training"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with postgres(folder, args.pg_bin.resolve()) as db:
            api_port, train_port = port(), port()
            train = f"http://{HOST}:{train_port}"
            base = f"http://{HOST}:{api_port}"
            env = dict(
                os.environ,
                DATABASE_URL=db,
                AUTOLEARN_ROOT=str(folder / "private"),
                TRAINING_API_KEY=secrets.token_hex(32),
                TRAINING_API_URL=train,
                JWT_SECRET_KEY=secrets.token_hex(32),
                YOLO_CONFIG_DIR=str(folder / "config"),
                MODELS_DIR=str(folder / "models"),
                TRAINING_DIR=str(folder / "runs"),
                DATASETS_DIR=str(folder / "sets"),
                TRAINING_CONCURRENCY="0",
                AUTOLEARN_WORKERS="1",
                RECAPTCHA_ENABLED="false",
                TRAINING_DEVICE="0" if args.cuda_python else "cpu",
                VERIFY_TRAINER=str(args.cuda_python.resolve()) if args.cuda_python else sys.executable,
                GENERIC_WEIGHTS_DIR=str(folder / "models"),
                PYTHONUTF8="1",
                OMP_NUM_THREADS="2",
            )
            server = f"import uvicorn; uvicorn.run('train_main:app',host='{HOST}',port={train_port})"
            # Mount the real frontend on this isolated user API to emulate the same-origin reverse proxy.
            admin = (
                "from user_api import app; from fastapi.staticfiles import StaticFiles; import uvicorn; "
                "app.mount('/', StaticFiles(directory='../mepdetect-frontend')); "
                f"uvicorn.run(app,host='{HOST}',port={api_port})"
            )
            with (
                service(folder, "mepdetect-training", server, train, env),
                service(folder, "mepdetect-user-api", admin, base, env),
            ):
                verify(folder, env, base, args.browser, args.screenshot)


if __name__ == "__main__":
    main()
