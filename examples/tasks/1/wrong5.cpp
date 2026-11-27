#include <bits/stdc++.h>
using namespace std;
int main(){int n;scanf("%d",&n);vector<long long>a(100000);for(int i=0;i<n;i++)scanf("%lld",&a.at(i));long long best=LLONG_MIN,cur=0;for(int i=0;i<n;i++){cur=max(cur+a[i],a[i]);best=max(best,cur);}printf("%lld\n",best);}
