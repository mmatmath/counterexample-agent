import sys,random
seed,mode=int(sys.argv[1]),sys.argv[2]
random.seed(seed)
if mode=="tiny": n=random.randint(1,4);V=3
elif mode=="small": n=random.randint(1,10);V=10 if random.random()<.75 else 10**9
elif mode=="edge":
    n=random.choice([1,2,200000]);V=10**9
else: n=200000;V=10**9
k=random.random()
if mode in("edge","max") and k<.3: a=[V]*n
elif mode in("edge","max") and k<.5: a=[-V]*n
else: a=[random.randint(-V,V) for _ in range(n)]
sys.stdout.write(f"{n}\n{' '.join(map(str,a))}\n")
