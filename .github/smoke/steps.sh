# round 2
ui() { python3 .github/smoke/ui.py "$@"; }
H() { echo "=== $1"; }
go() { adb shell am start -W -n com.dossiermd/.MainActivity --es nav_route "$1" >/dev/null; sleep 4; }
python3 - <<'P'
o=[b"<</Type/Catalog/Pages 2 0 R>>",b"<</Type/Pages/Kids[3 0 R]/Count 1>>",b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F 5 0 R>>>>>>"]
c=b"BT /F 24 Tf 40 100 Td (Smoke letter) Tj ET"; o+=[b"<</Length %d>>stream\n%s\nendstream"%(len(c),c),b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
b=b"%PDF-1.4\n"; x=[]
for i,q in enumerate(o): x.append(len(b)); b+=b"%d 0 obj%s\nendobj\n"%(i+1,q)
s=len(b); b+=b"xref\n0 6\n0000000000 65535 f \n"+b"".join(b"%010d 00000 n \n"%q for q in x)+b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"%s
open("/tmp/letter.pdf","wb").write(b)
P
adb push /tmp/letter.pdf /sdcard/Download/letter.pdf; adb shell am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file:///sdcard/Download/letter.pdf >/dev/null
ui "tap=Add something" sleep=3 "tap=Document" sleep=4 "tap=Choose a file" sleep=1 "tap=Choose file" sleep=6; H picker; ui show shot=/tmp/r/1.png; ui "tap=letter.pdf" sleep=5; H picked; ui show shot=/tmp/r/2.png
ui "tap=Upload" sleep=10; H uploaded; ui show shot=/tmp/r/3.png
