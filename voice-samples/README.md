# 配置 Jesnieco 的本地语音

仓库不含录音、声纹、参考台词、模型及个人环境。请只使用自己拥有权利或已获授权用于语音合成的声音。参考材料保存在项目和同步目录之外。以下准备步骤适用于 Apple Silicon Mac。

## 首次配置

1. 准备一个独立、可信的 Python 3.11 虚拟环境，安装 `mlx-audio==0.6.8` 和 `scipy`。使用带独立标准库、可复制的 Python 发行版，安装目录与模型目录中的文件需为普通文件。应用桥接服务的 Python 3.12 环境分开配置。
2. 准备完整的 Qwen3-TTS-12Hz-1.7B-Base MLX 4 位模型目录，包含分词器和语音分词器。脚本按 `scripts/prepare_voice.py` 的 `PINNED` 表核验两个模型权重。请使用对应版本，权重不符时先核查来源。
3. 准备单声道 24 kHz、16 位 PCM WAV 和内容逐字对应的 UTF-8 文本。选一段清楚、无背景音乐的普通话录音。WAV 不超过 8 MiB，文本不超过 4096 字节。
4. 在项目根目录执行下列命令。将示例路径替换为本机的实际路径。

```bash
umask 077
python3.12 -I -B scripts/prepare_voice.py \
  --env "/path/to/venv311" \
  --model "/path/to/qwen3-tts-base-4bit" \
  --wav "/path/to/authorized.wav" \
  --text "/path/to/transcript.txt"
```

脚本在 `~/Library/Application Support/Jesnieco Voice/jesnieco-tts` 准备私有副本。首次导入请自行确认两个输入的来源和对应关系。工具检查录音格式、文本与文件权限，核对模型权重并离线试合成。通过后写入本机的 `manifest.json`，记录模型、解释器、参考音、对应文本的 SHA-256 和依赖版本。此步骤不会启动或重启桥接服务。

## 复查与更换

重复运行 `python3.12 -I -B scripts/prepare_voice.py` 可复核清单并离线试音。桥接安装器会校验模型、解释器和参考文件，语音进程启动时再次校验参考音和文本。校验异常请检查文件来源，不要直接重写清单。

更换参考音前先停止自己的桥接服务，妥善备份并移走原 `jesnieco-tts` 目录，再使用新文件执行首次配置。原目录可用于回退。不要将私有运行目录或任何参考文件提交到代码库。

## English · Bring your own voice

Use only a recording you are authorized to synthesize. Keep the WAV, transcript,
weights and runtime outside this repository. The bridge needs Python 3.12.
Speech synthesis runs separately in a trusted Python 3.11 environment containing
`mlx-audio==0.6.8` and SciPy. The Python distribution must be self-contained
and relocatable. The preparation script requires a complete Qwen3-TTS-12Hz-1.7B-Base
MLX 4-bit model including its tokenizers. Compare both weight hashes with
`PINNED` in [prepare_voice.py](../scripts/prepare_voice.py).

Use a quiet Mandarin recording, mono PCM16 WAV at 24 kHz (up to 8 MiB),
and a matching UTF-8 transcript (up to 4096 bytes). Run the command above
from the repository root with your own paths. It copies private inputs,
checks permissions, tests synthesis offline and records a local integrity
manifest. Re-run without arguments to verify an existing setup. See the
[bilingual installation guide](../docs/SETUP.md) for the full procedure.
