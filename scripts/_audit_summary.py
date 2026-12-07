import json, numpy as np
d=json.load(open('results/v8_50seed_audit.json'))
for mode in ['all','day','night']:
    v=np.array([r['avg_contract'] for r in d[mode]['rows']])
    print(mode)
    print(' n',len(v))
    print(' mean',v.mean(),' median',np.median(v),' std',v.std(),' min(best)',v.min(),' max(worst)',v.max())
    for thr in [45,66,80,100]:
        print(f' pass<=-{thr}', int((v<=-thr).sum()), '/50')
    dd=np.array([r['dd'] for r in d[mode]['rows']])
    pf=np.array([r['pf'] for r in d[mode]['rows']])
    tr=np.array([r['trades'] for r in d[mode]['rows']])
    print(' pf mean',pf.mean(),' dd mean',dd.mean(),' trades mean',tr.mean())
