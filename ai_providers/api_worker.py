"""Disposable API process. Protocol is private stdin/stdout; errors never echo input."""
import json
from pathlib import Path
import sys
from time import monotonic
from urllib.error import HTTPError, URLError

# Parent invokes this file by absolute path from an empty temporary directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_providers as providers


def main():
    envelope = {"draft": {}, "status": "invalid"}
    try:
        job = json.loads(sys.stdin.read(8 * 1024 * 1024))
        timeout = job["deadline"] - monotonic()
        if timeout > 0:
            config = providers.normalize_config(job["config"])
            if config["provider"] not in providers.CLI_NAMES and config["provider"] != "off":
                draft = providers._api_request_sync(job["data"], job["schema"], job["instructions"], timeout, config)
                if monotonic() < job["deadline"]:
                    envelope["draft"] = draft
                    message = providers._STATUS.get()
                    envelope["status"] = "missing_key" if "密钥" in message else "missing_model" if "模型名称" in message else "ok"
    except HTTPError as error:
        envelope["status"] = "unauthorized" if error.code in {401, 403} else "quota" if error.code == 429 else "service_error"
    except TimeoutError:
        envelope["status"] = "timeout"
    except URLError as error:
        envelope["status"] = "timeout" if isinstance(error.reason, TimeoutError) else "service_error"
    except OSError:
        envelope["status"] = "service_error"
    except Exception:
        pass
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False))


if __name__ == "__main__":
    main()
