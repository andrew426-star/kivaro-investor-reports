import pyarrow as pa, pyarrow.csv as pacsv, pyarrow.parquet as pq, pyarrow.compute as pc
from pathlib import Path
src = Path('data/raw/ES_continuous_1s_backadjusted.csv')
tmp = Path('data/es_front_month_24h.parquet.tmp')
out = Path('data/es_front_month_24h.parquet')
month_map = {'H':'Mar','M':'Jun','U':'Sep','Z':'Dec'}
read_opts = pacsv.ReadOptions(block_size=64*1024*1024)
parse_opts = pacsv.ParseOptions(delimiter=',', quote_char='"')
convert_opts = pacsv.ConvertOptions(column_types={'timestamp_utc':pa.string(),'contract':pa.string(),'open':pa.float64(),'high':pa.float64(),'low':pa.float64(),'close':pa.float64(),'volume':pa.int64()})
writer=None; total=0
try:
    for i,batch in enumerate(pacsv.open_csv(src, read_options=read_opts, parse_options=parse_opts, convert_options=convert_opts)):
        ts = pc.assume_timezone(pc.strptime(batch.column('timestamp_utc'), format='%Y-%m-%d %H:%M:%S', unit='s'), 'UTC')
        codes = batch.column('contract').to_pylist()
        names = [f"20{c[3:5]}-{month_map.get(c[2],'?')}" for c in codes]
        tbl = pa.table({'timestamp':ts,'open':batch.column('open'),'high':batch.column('high'),'low':batch.column('low'),'close':batch.column('close'),'volume':batch.column('volume'),'contract_name':pa.array(names)})
        if writer is None: writer = pq.ParquetWriter(tmp, tbl.schema, compression='snappy')
        writer.write_table(tbl)
        total += tbl.num_rows
        if i % 10 == 0:
            print(f'batch {i} rows {total}', flush=True)
finally:
    if writer: writer.close()
tmp.replace(out)
print('DONE', total, out.stat().st_size, flush=True)
