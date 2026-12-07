import json
p='results/v9_targeted_robust.json'
try:
    d=json.load(open(p))
    for k,v in d.items():
        t=v['test50']
        print(k, 'mean',t['mean_avg_contract'],'median',t['median_avg_contract'],'worst',t['worst_avg_contract'],'pass',t['pass_n100'])
except Exception as e:
    print('err',e)
