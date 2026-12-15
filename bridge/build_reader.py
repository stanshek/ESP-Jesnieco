"""Build in a private local directory, never in the synchronized source tree."""
import os
from pathlib import Path
import subprocess
import tempfile


def build_reader(directory):
    source = Path(__file__).resolve().parents[1] / 'scripts' / 'DocumentText.swift'
    target = directory / 'DocumentText'
    with tempfile.TemporaryDirectory(dir=directory) as stage:
        output = Path(stage) / target.name
        subprocess.run(['/usr/bin/swiftc', '-swift-version', '6', '-O', str(source), '-o', str(output)],
                       check=True, timeout=120)
        output.chmod(0o700)
        os.replace(output, target)
