[简体中文](README.md) | English

# Subtitle Workshop · 字幕工坊

Extract subtitles from a source video, align them with a second video and export a new video with selectable subtitle tracks. Use the full workflow, run a single step or queue multiple jobs.

## macOS

Download the Apple Silicon DMG from [releases](https://github.com/JasperJiang/video-subtitle-extractor/releases/latest) and drag the app into Applications. The app uses an ad hoc signature and has not been notarized by Apple.

1. Load video A and choose local OCR or select one or more embedded text tracks. You can also import SRT or ASS files.
2. Load the target video B. Match the same scene in both previews and confirm the timing. Automatic matching is optional.
3. Choose an output folder and add the job to the queue. The original video stays intact. By default, the new file uses the target container and adds `-C` to its name.

Press Command and comma to open settings. General covers output, queue preferences and updates. OCR covers recognition and filtering. Video Processing covers performance and decoding. Some features described here are available in the source build ahead of the latest release.

## Development

Run these commands from the repository root on macOS.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python gui.py
```

See the [macOS packaging guide](packaging/macos/README.md), [Windows and Linux notes](docs/desktop.md) and [issue tracker](https://github.com/JasperJiang/video-subtitle-extractor/issues).

## License

Based on Video Subtitle Extractor. See [Apache License 2.0](LICENSE) and [original project credits](NOTICE).
