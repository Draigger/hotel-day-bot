"""Check a finished day from its log:  python audit.py logs/practice3.jsonl"""
import collections, json, sys
sys.stdout.reconfigure(encoding='utf-8')
r=[json.loads(l) for l in open(sys.argv[1],encoding='utf-8')]
t=lambda s:int(s[:2])*60+int(s[3:5])
dirty,worst,arr,seen,books,msg,rep,hist={}, {}, {}, {}, {}, {}, {}, collections.defaultdict(list)
for x in r:
    a=x.get('answer') or {}
    for b in a.get('bookings',[]): books[b['booking_id']]=b
    for e in a.get('events',[]):
        d=e['data']
        if e['type']=='booking.created': books.setdefault(d['booking_id'],d)
        if e['type']=='guest.arrived': arr[d['booking_id']]=t(e['occurred_at'])
        if e['type']=='message.received': msg[d['message_id']]=t(e['occurred_at'])
    if x['path']=='/reply' and x['status']==200: rep[x['body']['message_id']]=t(a['hotel_time'])
    if x['path']=='/rooms' and x['status']==200 and 'rooms' in a:
        now=t(a['hotel_time'])
        for q in a['rooms']:
            n=q['room']
            if q['occupied_by']:
                seen.setdefault(q['occupied_by'],(now,n))
                if not hist[q['occupied_by']] or hist[q['occupied_by']][-1]!=n: hist[q['occupied_by']].append(n)
            if not q['clean']: dirty.setdefault(n,now); worst[n]=max(worst.get(n,0),now-dirty[n])
            else: dirty.pop(n,None)
print('calls',collections.Counter(x['status'] for x in r))
print('longest dirty (min):',sorted(worst.items(),key=lambda k:-k[1])[:4])
print('reply delays:',{m:rep.get(m,9999)-at for m,at in msg.items()})
print('moved:',{b:h for b,h in hist.items() if len(h)>1})
for b,at in arr.items():
    k=books.get(b,{}); print(b,'wait',seen[b][0]-at if b in seen else 'NEVER PLACED','room',seen.get(b,(0,0))[1],k.get('room_type'),'step_free' if k.get('step_free') else '',k.get('comment'))
