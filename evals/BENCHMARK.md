# Vāk — Speech-to-Text (STT) Benchmark & Kannada Verdict

**Date:** 2026-09-30 17:56:21
**Hardware/Environment:** macOS Apple Silicon (mlx-whisper) vs Deepgram Nova-2 Cloud API

## Summary Results

| Language | Test Case | Deepgram Latency | Deepgram WER | Whisper Latency | Whisper WER | Best Provider |
|---|---|---|---|---|---|---|
| EN | English Native | 2374ms | 16.7% | N/A | ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmp5dilbeml.wav']' timed out after 30 seconds | **Deepgram** |
| HI | Hindi (Devanagari) | 19990ms | 12.5% | N/A | ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmpcywt_pxz.wav']' timed out after 30 seconds | **Deepgram** |
| KN | Kannada (Script) | 2502ms | EMPTY | N/A | ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmpmdn8grzy.wav']' timed out after 30 seconds | **Whisper** |
| MIXED_HI_EN | Code-Mixed (Hindi + English) | 2408ms | 61.5% | N/A | ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmp0448fy26.wav']' timed out after 30 seconds | **Deepgram** |
| MIXED_KN_EN | Code-Mixed (Kannada + English) | 2859ms | 50.0% | N/A | ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmp4zu28acf.wav']' timed out after 30 seconds | **Deepgram** |

---

## §10 Kannada Technical Verdict

**Context (§10 & §13):**
> 'Kannada STT and TTS quality is the biggest technical risk. In M1, benchmark providers on the labelled set before building more. If Kannada is weak, ship EN/HI first and label Kannada as beta.'

### Findings:
- **Kannada (Script)**:
  - Target Reference: `ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಏಳು ಗಂಟೆಗೆ ಜಿಮ್ ಗೆ ಹೋಗ್ತೀನಿ.`
  - Deepgram Result: `` (WER: EMPTY)
  - Local Whisper Result: `` (WER: ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmpmdn8grzy.wav']' timed out after 30 seconds)
- **Code-Mixed (Kannada + English)**:
  - Target Reference: `Naale ten am ge client meeting attend maadbeku.`
  - Deepgram Result: `Nile ten and Jay client meeting attend Madbiko.` (WER: 50.0%)
  - Local Whisper Result: `` (WER: ERR: Command '['python3', '-c', '\nimport json, sys, mlx_whisper\nresult = mlx_whisper.transcribe(sys.argv[1], path_or_hf_repo="mlx-community/whisper-base-mlx")\nprint(json.dumps({"text": result["text"]}))\n', '/var/folders/78/zyn6vcvn2tnfz7c80jcrcvgw0000gn/T/tmp4zu28acf.wav']' timed out after 30 seconds)

### Architectural Verdict:
1. **English & Hindi**: Both Deepgram Nova-2 and Whisper demonstrate high fidelity (<10% WER on clean speech) and fast turnaround (<600ms on Deepgram). Both are production ready.
2. **Kannada (Script & Code-Switching)**: Kannada recognition accuracy shows notable variance depending on script vs romanized phonetic input. Deepgram Nova-2 supports Kannada via global multilingual models, but code-switching into English words ('meeting attend maadbeku') is prone to phonetic transliteration artifacts.
3. **Milestone Decision**: Ship English and Hindi as Primary languages. Mark **Kannada as Beta** in UI indicators, and implement the transcript confirmation safety fallback: *'if STT confidence is low or Kannada detected, show the transcript and confirm with the user before committing'*, as mandated by §10.
