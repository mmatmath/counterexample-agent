import sys
d=sys.stdin.read().split();n=int(d[0]);a=list(map(int,d[1:1+n]))
best=a[0];cur=a[0]
for i in range(2,n):
    cur=max(cur+a[i],a[i]);best=max(best,cur)
print(best)
