from datetime import datetime,timedelta,timezone
import csv
import io
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

import nyc_archive as nyc
from station_workbench import bundle, run


def make_csv(m=11,boro='Queens',amount=9):
    out=io.StringIO(newline='')
    w=csv.writer(out);w.writerow(nyc.FIELDS)
    for d in (2,3,4):
        for h in range(24):
            for mi in (0,15,30,45):
                w.writerow([765,342,'NB',2024,m,d,h,mi,amount,boro])
    return out.getvalue().encode()


class ArchiveTests(unittest.TestCase):
    def test_dst_quality_and_scope_identity(self):
        now=datetime(2025,1,1,tzinfo=timezone.utc)
        q=nyc.tagged_query(2024,11,'Queens',now)
        src,meta,data=nyc.decode_csv(make_csv(),q,now.isoformat(),bundle)
        self.assertEqual(src['raw_rows'],288)
        self.assertEqual(src['withheld_civil_quarters'],4)
        self.assertEqual(meta['765-342-NB']['borough'],'Queens')
        self.assertEqual(len(data['765-342-NB']),71)
        with self.assertRaises(nyc.SourceRefused):
            nyc.decode_csv(make_csv(boro='Brooklyn'),q,now.isoformat(),bundle)
        with self.assertRaises(nyc.SourceRefused):
            nyc.tagged_query(2024,11,"Queens' OR 1=1",now)

    def test_validation_fault_and_version_roundtrip(self):
        with tempfile.TemporaryDirectory() as p:
            p=Path(p)
            at=datetime(2025,1,1,tzinfo=timezone.utc)
            a=nyc.refresh(p,2024,11,'Queens',bundle,lambda _:make_csv(),at)
            active=(p/nyc.CURRENT).read_bytes()
            with self.assertRaisesRegex(nyc.SourceRefused,'cooldown'):
                nyc.refresh(p,2024,11,'Queens',bundle,lambda _:'must never run',at+timedelta(minutes=15))
            with self.assertRaises(nyc.SourceRefused):
                nyc.refresh(p,2024,11,'Queens',bundle,lambda _:b'<html>',at+timedelta(hours=2))
            self.assertEqual((p/nyc.CURRENT).read_bytes(),active)
            b=nyc.refresh(p,2024,11,'Queens',bundle,lambda _:make_csv(amount=9),at+timedelta(hours=4))
            self.assertEqual(b['state'],'unchanged')
            self.assertFalse((p/nyc.PRIOR).exists())
            c=nyc.refresh(p,2024,11,'Queens',bundle,lambda _:make_csv(amount=42),at+timedelta(hours=6))
            self.assertNotEqual(c['source_sha256'],a['source_sha256'])
            self.assertEqual((p/nyc.PRIOR).read_bytes(),active)
            self.assertEqual(nyc.cached(p,bundle,True)[0]['raw_sha256'],a['source_sha256'])
            self.assertEqual(run(nyc.cached(p,bundle))['source']['raw_sha256'],c['source_sha256'])
            with (p/nyc.CURRENT).open('r+b') as f:f.seek(0);f.write(b'_')
            with self.assertRaises(ValueError):nyc.cached(p,bundle)
            self.assertEqual(nyc.cached(p,bundle,True)[0]['raw_sha256'],a['source_sha256'])

    def test_portable_two_source_receipt_and_mismatch(self):
        with tempfile.TemporaryDirectory() as p:
            p=Path(p); at=datetime(2025,1,1,tzinfo=timezone.utc)
            a=nyc.refresh(p,2024,10,'Queens',bundle,lambda _:make_csv(m=10),at)
            b=nyc.refresh(p,2024,11,'Queens',bundle,lambda _:make_csv(m=11),at+timedelta(hours=2))
            cmd=[sys.executable,'-B','f01.py','compare-nyc','--nyc-cache',str(p),
                 '--expected-earlier-sha256',a['source_sha256'],'--expected-active-sha256',b['source_sha256']]
            receipt=json.loads(subprocess.check_output(cmd))
            self.assertNotIn('sites',receipt)
            self.assertEqual((receipt['clock_compatible_groups'],receipt['scored_groups']),(1,0))
            self.assertEqual(json.loads(subprocess.check_output(cmd+['--expected-result-sha256',receipt['result_sha256']])),receipt)
            for try_cmd in (cmd[:-1]+['0'*64],cmd+['--expected-result-sha256','0'*64]):
                bad=subprocess.run(try_cmd,capture_output=True)
                self.assertNotEqual(bad.returncode,0)
                self.assertIn(b'fingerprint mismatch',bad.stderr)
                self.assertEqual(bad.stdout,b'')

    def test_denial_stops_further_calls(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);t=datetime(2025,1,1,tzinfo=timezone.utc)
            calls=[]
            def no(q):
                calls.append(q);raise nyc.SourceRefused('HTTP 403','access_denied')
            with self.assertRaises(nyc.SourceRefused):nyc.refresh(p,2024,11,'all',bundle,no,t)
            with self.assertRaises(nyc.SourceRefused):nyc.refresh(p,2024,11,'all',bundle,no,t+timedelta(days=1))
            self.assertEqual(len(calls),1)


if __name__=='__main__':unittest.main()
