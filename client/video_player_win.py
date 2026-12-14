import os
import subprocess
import tempfile
import textwrap
from pathlib import Path


def play_fullscreen_mp4(path: str | Path, volume_percent: int = 100) -> None:
    video = Path(path).resolve()
    if not video.exists():
        raise FileNotFoundError(str(video))
    vol = max(0.0, min(1.0, float(volume_percent) / 100.0))
    script = textwrap.dedent(
        f"""
        $ErrorActionPreference = 'Stop'
        Add-Type -AssemblyName PresentationFramework
        Add-Type -AssemblyName PresentationCore
        Add-Type -AssemblyName WindowsBase
        Add-Type -AssemblyName System.Windows.Forms
        $script:allowClose = $false
        $path = '{str(video).replace("'", "''")}'
        $vol = {vol}
        [System.Windows.Forms.Cursor]::Hide()
        $window = New-Object System.Windows.Window
        $window.Title = 'RemoSpeaker'
        $window.WindowStyle = [System.Windows.WindowStyle]::None
        $window.ResizeMode = [System.Windows.ResizeMode]::NoResize
        $window.WindowState = [System.Windows.WindowState]::Maximized
        $window.Topmost = $true
        $window.Background = [System.Windows.Media.Brushes]::Black
        $window.ShowInTaskbar = $false
        $window.Cursor = [System.Windows.Input.Cursors]::None
        $window.Focusable = $true
        $media = New-Object System.Windows.Controls.MediaElement
        $media.LoadedBehavior = [System.Windows.Controls.MediaState]::Manual
        $media.UnloadedBehavior = [System.Windows.Controls.MediaState]::Close
        $media.Stretch = [System.Windows.Media.Stretch]::UniformToFill
        $media.Volume = $vol
        $media.Source = [Uri]::new($path)
        $window.Content = $media
        $finish = {{
            $script:allowClose = $true
            try {{ $media.Stop() }} catch {{}}
            try {{ $window.Close() }} catch {{}}
        }}
        $media.Add_MediaEnded($finish)
        $media.Add_MediaFailed($finish)
        $window.Add_Loaded({{
            $window.Activate()
            $media.Play()
        }})
        $window.Add_PreviewKeyDown({{
            param($sender, $e)
            $e.Handled = $true
        }})
        $window.Add_KeyDown({{
            param($sender, $e)
            $e.Handled = $true
        }})
        $window.Add_Closing({{
            param($sender, $e)
            if (-not $script:allowClose) {{ $e.Cancel = $true }}
        }})
        $null = $window.ShowDialog()
        [System.Windows.Forms.Cursor]::Show()
        """
    ).strip()
    fd, ps_path = tempfile.mkstemp(prefix="remo_vid_", suffix=".ps1")
    os.close(fd)
    try:
        Path(ps_path).write_text(script, encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                ps_path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=None,
            creationflags=flags,
        )
        if completed.returncode != 0:
            err = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(err or f"Video player exit {completed.returncode}")
    finally:
        try:
            Path(ps_path).unlink(missing_ok=True)
        except Exception:
            pass
