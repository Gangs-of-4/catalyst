"""Text-only test of the language model: no sound, just the real prompt and tools against the twelve
fake patients. Usage: brain.py [model] [effort] [rounds]"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from scenarios import CASES, PATIENT, goal, judge, read_back
from shop import SARVAM_API_KEY, Shop
from src.safety.guard import ERROR, FALSE_CLAIM, MEDICAL

URL = "https://api.sarvam.ai/v2/chat/completions"
http = httpx.Client(timeout=60, headers={"Authorization": f"Bearer {SARVAM_API_KEY}"})


def chat(messages, model, effort, tools=None, temperature=0.3):
    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": 1500,
        "reasoning_effort": effort,
    }
    if tools:
        body["tools"] = [{"type": "function", "function": f} for f in tools]
    for wait in (2, 5, 15, 30, 30, None):  # 60 requests a minute are shared by every caller
        r = http.post(URL, json=body)
        if r.status_code in (429, 500, 502, 503) and wait:
            time.sleep(wait)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code} {r.text[:300]}")
        j = r.json()
        return j["choices"][0]["message"], j.get("usage") or {}


def play(case, model, effort, tag):
    c = Shop(f"{tag}-{case.key}", case.template)
    if case.before:
        case.before(c)
    agent = [{"role": "system", "content": c.system}, {"role": "assistant", "content": c.greeting}]
    patient = [
        {"role": "system", "content": PATIENT.format(goal=goal(case))},
        {"role": "user", "content": c.greeting},
    ]
    said, lines, tokens, times, guard, over = (
        [c.greeting],
        ["A: " + c.greeting],
        [0, 0, 0],
        [],
        c.guard,
        False,
    )
    for _ in range(16):
        line = (
            chat(patient, "sarvam-105b", "none", temperature=0.5)[0].get("content") or ""
        ).strip()
        done, line = "[END]" in line, line.replace("[END]", "").strip()
        patient.append({"role": "assistant", "content": line or "ठीक है"})
        lines.append("P: " + line)
        agent.append({"role": "user", "content": line or "ठीक है"})
        spoken, corrected = "", False
        for _ in range(6):
            t = time.time()
            m, u = chat(agent, model, effort, c.schemas)
            times.append(time.time() - t)
            tokens[0] += u.get("prompt_tokens", 0)
            tokens[1] += u.get("completion_tokens", 0)
            tokens[2] += (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            guard.start_reply()
            text = guard.feed(m.get("content") or "") + guard.finish()
            spoken += text
            calls = m.get("tool_calls") or []
            agent.append(
                {"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})}
            )
            for k in calls:
                try:
                    args = json.loads(k["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                name = k["function"]["name"]
                result = "OK" if name == "end_call" else c.run_tool(k["id"], name, args)
                over = over or name == "end_call"
                lines.append(f"   [{name} {json.dumps(args, ensure_ascii=False)} -> {result[:90]}]")
                agent.append({"role": "tool", "tool_call_id": k["id"], "content": result})
            stopped = guard.stopped  # what the voice pipeline does after a block (spoken_guard.py)
            if stopped and stopped.blocked == MEDICAL:
                c.report_advice()
            if stopped and stopped.blocked in (FALSE_CLAIM, ERROR) and not calls:
                if not corrected:
                    corrected = True
                    agent.append({"role": "user", "content": c.correction(stopped.detail)})
                    continue
                c.request_callback(stopped.detail)
            if not calls or over:
                break
        said.append(spoken)
        lines.append("A: " + spoken)
        patient.append(
            {"role": "user", "content": (spoken or "(silence)") + read_back(case, spoken)}
        )
        if done or over:
            break
    return (
        case.key,
        judge(case, c, said),
        lines,
        tokens,
        times,
        [f"{b.blocked}:{b.detail}" for b in guard.blocks],
    )


if __name__ == "__main__":
    model = sys.argv[1] if len(sys.argv) > 1 else "sarvam-105b"
    effort = sys.argv[2] if len(sys.argv) > 2 else "none"
    # Each case gets its own process-wide env var for its database, so cases run one per process.
    import subprocess

    if len(sys.argv) > 4:
        case = next(c for c in CASES if c.key == sys.argv[4])
        print(json.dumps(play(case, model, effort, "t" + sys.argv[3]), ensure_ascii=False))
        sys.exit()

    def one(key_round):
        key, n = key_round
        r = subprocess.run(
            [sys.executable, "-X", "utf8", __file__, model, effort, str(n), key],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return [key, ["CRASH " + r.stderr[-300:]], [], [0, 0, 0], [], []]

    jobs = [(c.key, n) for n in range(int(sys.argv[3]) if len(sys.argv) > 3 else 1) for c in CASES]
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(one, jobs))
    for key, bad, lines, tok, times, hits in results:
        print(
            f"{'PASS' if not bad else 'FAIL'} {key:17} {bad or ''} guard={hits} tokens={tok} max_llm={max(times, default=0):.1f}s"
        )
    for key, bad, lines, *_ in results:
        if bad:
            print(f"\n--- {key}\n" + "\n".join(lines))
    print(f"\n{model}/{effort}: {sum(not r[1] for r in results)}/{len(results)} passed")
