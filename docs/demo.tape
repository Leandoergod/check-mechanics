# Demo: check_mechanics --cmd on three commands from examples/ and one clean command.
# Build with vhs from the repository root of a clean checkout:
#   vhs docs/demo.tape
Output docs/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1200
Set Height 420
Set Padding 16
Set Framerate 10
Set TypingSpeed 10ms

# the first keystroke of a session can be lost: spend it on a throwaway key, then clear
Hide
Sleep 1s
Type "x"
Backspace
Ctrl+L
Sleep 500ms
Show

Type `python check_mechanics.py --cmd 'grep -c foo f.md | head -3 && echo done'; echo "exit=$?"`
Sleep 300ms
Enter
Sleep 2500ms

Type `python check_mechanics.py --cmd 'curl -X PATCH https://api.example.com/items/1 -d @item.json'`
Sleep 300ms
Enter
Sleep 3500ms

Type `python check_mechanics.py --cmd 'python report.py' --stderr examples/encoding-crash.txt`
Sleep 300ms
Enter
Sleep 3000ms

Type `python check_mechanics.py --cmd 'grep -c foo f.md'; echo "exit=$?"`
Sleep 300ms
Enter
Sleep 3s
