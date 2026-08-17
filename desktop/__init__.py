"""VG Vox: clinical dictation as a system-wide Windows utility.

Press the hotkey anywhere in Windows, speak, press it again, and the corrected
transcript is inserted into whatever field has focus -- an EMR, Word, a chat
box.

It is deliberately light. There is no server, no browser and no second
runtime: `stt.py` and `corrector.py` are imported in-process from
`server/`, so a dictation never crosses a socket. Everything else is ctypes
against Win32, which is already in the standard library. The only dependency
this adds over the backend is `sounddevice`, to open the microphone.
"""
