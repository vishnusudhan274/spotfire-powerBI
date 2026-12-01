import zipfile
import glob

dxp = glob.glob(r"C:\Users\Lakshna Devi\Downloads\*.dxp")[0]

with zipfile.ZipFile(dxp) as z:
    xml = z.read("AnalysisDocument.xml").decode("utf-8")

for object_id in ["147", "165", "112"]:
    marker = f'<Object Id="{object_id}"'
    start = xml.find(marker)

    print()
    print("=" * 80)
    print(f"OBJECT {object_id}")
    print("=" * 80)

    if start == -1:
        print("NOT FOUND")
        continue

    print(xml[start:start + 5000])