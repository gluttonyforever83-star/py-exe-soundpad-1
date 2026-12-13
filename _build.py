import PyInstaller.__main__
PyInstaller.__main__.run(["--noconfirm","--onefile","--noconsole","--name","soundpad-1","--runtime-hook","_rt_hook.py","--collect-all","customtkinter","soundpad (1).py"])
