"""Launcher for hosts that only offer a 'main file' setting.

On every start it syncs the server with GitHub, installs the dependencies, then runs the bot.
Your .env and the data/ folder are never touched.
"""
import os
import subprocess
import sys

REPO = os.environ.get("REPO_URL", "https://github.com/Aryan-Gupta-9803/anime-prediction-bot.git")
BRANCH = "main"


def run(*cmd, check=True):
    return subprocess.run(cmd, check=check)


def sync():
    try:
        if not os.path.isdir(".git"):
            run("git", "init", "-q")
            run("git", "symbolic-ref", "HEAD", f"refs/heads/{BRANCH}")
        if run("git", "remote", "add", "origin", REPO, check=False).returncode != 0:
            run("git", "remote", "set-url", "origin", REPO)
        run("git", "fetch", "-q", "origin", BRANCH)
        run("git", "reset", "-q", "--hard", f"origin/{BRANCH}")
        print("Synced with GitHub.", flush=True)
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"Could not update from GitHub ({e}). Using the code already on the server.", flush=True)


sync()
if not os.path.exists("bot.py"):
    sys.exit("bot.py is missing and GitHub could not be reached. Check the server's internet access and REPO_URL.")
if os.path.exists("requirements.txt"):
    run(sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt", check=False)
os.execv(sys.executable, [sys.executable, "bot.py"])
