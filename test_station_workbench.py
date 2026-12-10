import csv
from datetime import datetime, timedelta, timezone
import io
import subprocess
import sys
import unittest
from station_workbench import analyse_station, bundle, clock, fixture, nyc_rows, run, station_rows


class StationTests(unittest.TestCase):
    def test_dst_folds_and_spring_gap(self):
        m={'timezone':'America/New_York','timestamp_basis':'local_wall'}
        for s in ('2025-11-02T01:00','2025-03-09T02:00'):
            with self.assertRaisesRegex(ValueError,'Ambiguous or nonexistent'):
                clock(s,m)
        m['timestamp_basis']='local_offset'
        a=clock('2025-11-02T01:00-04:00',m)
        b=clock('2025-11-02T01:00-05:00',m)
        self.assertEqual(b-a,timedelta(hours=1))
        with self.assertRaisesRegex(ValueError,'offset conflicts'):
            clock('2025-03-09T02:00-05:00',m)
        m['timestamp_basis']='utc'
        self.assertEqual(a,clock('2025-11-02T05:00Z',m))

    def test_station_missing_bad_and_duplicate(self):
        raw,m=fixture()
        _,s,_=station_rows(raw,m)
        self.assertTrue(any(q=='estimated' for v in s.values() for _,q in v.values()))
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            station_rows(raw+raw.splitlines(keepends=True)[1],m)
        with self.assertRaisesRegex(ValueError,'not contain a count'):
            station_rows(raw.replace(b',,missing',b',12,missing',1),m)

    def test_quarter_rollup_no_replacement_for_missing(self):
        out=io.StringIO(newline=''); w=csv.writer(out)
        w.writerow('requestid segmentid direction yr m d hh mm vol'.split())
        for h,vs in ((0,[1,2,3,4]),(1,[3,2,-1,4])):
            for i,n in enumerate(vs):
                w.writerow([123,456,'NB',2024,10,11,h,15*i,n])
        b=out.getvalue().encode()
        _,s,audit=nyc_rows(b,'America/New_York')
        self.assertEqual(list(s['123-456-NB'].values()),[(10,'observed'),(None,'missing')])
        self.assertEqual(audit['quarters'],8)
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            nyc_rows(b+b.splitlines(keepends=True)[1],'America/New_York')

    def test_horizon_leakage_interval_and_delay(self):
        raw,m=fixture(); inp=bundle(raw,'fictional','2025-11-20',m); _,meta,d=inp
        site='north';series=d[site]
        r=analyse_station(series,meta[site],6,2,'civil',4,None,None)
        t=datetime.fromisoformat(r['period']['first_holdout_utc'])+timedelta(hours=13)
        mutated={k:(999999,'observed') if k==t else v for k,v in series.items()}
        q=analyse_station(mutated,meta[site],6,2,'civil',4,None,None)
        x,y=[[e for e in p['time_series'] if e['utc']==t.isoformat()][0] for p in (r,q)]
        for k in ('point','fixed_band','rolling_band'):
            self.assertEqual(x[k],y[k])
        self.assertNotEqual(x['actual'],y['actual'])
        self.assertEqual(r['fold1_hours_in_span'],1)
        self.assertEqual(len({v['n'] for v in r['baseline_metrics'].values()}),1)

    def test_missing_forecast_and_filter_no_retune(self):
        raw,m=fixture(); inp=bundle(raw,'fictional','2025-11-20',m)
        a=run(inp,site_ids=['north'],horizons=(1,6))
        b=run(inp,site_ids=['north'],horizons=(1,6),start='2025-11-13',end='2025-11-13')
        for h in ('1','6'):
            x=a['stations']['north'][h];y=b['stations']['north'][h]
            self.assertEqual(x['baseline_metrics'],y['baseline_metrics'])
            self.assertGreater(x['no_paired_forecast_or_label'],0)
            self.assertLess(len(y['time_series']),len(x['time_series']))

    def test_primary_render(self):
        r=subprocess.run([sys.executable,'-B','f01.py','station','--demo','--format','html'],check=True,capture_output=True,text=True)
        self.assertIn('FICTIONAL DEMO',r.stdout)
        self.assertIn('Identical holdout targets',r.stdout)
        self.assertIn('Forecast baseline comparison',r.stdout)


if __name__=='__main__':unittest.main()
