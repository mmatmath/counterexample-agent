import sys
t=sys.stdin.buffer.read().split()
try:
    n=int(t[0]); assert 1<=n<=200000 and len(t)==n+1
    assert all(abs(int(x))<=10**9 for x in t[1:])
except Exception as e:
    print("invalid",e,file=sys.stderr); sys.exit(1)
