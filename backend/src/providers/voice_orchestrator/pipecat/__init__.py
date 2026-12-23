"""Our own voice stack: Pipecat runs the call, Sarvam hears, thinks and speaks (ADR-0040).

Needs `requirements-voice.txt`. Nothing outside this folder may import it at module level: the
backend on Vercel doesn't have Pipecat installed."""
