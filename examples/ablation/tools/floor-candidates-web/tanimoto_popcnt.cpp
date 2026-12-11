// Témoin de plancher pour tanimoto : popcount matériel, comptes de bits précalculés, tri partiel.
// Même sortie que la référence (sans l'option full).
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>
__attribute__((target("popcnt"))) static int pc(std::uint64_t v){return __builtin_popcountll(v);}
static std::uint32_t mix(std::uint32_t t, std::uint32_t seed){std::uint32_t x=t*0x9E3779B1u^seed*0x85EBCA77u;x^=x>>16;x*=0x7FEB352Du;x^=x>>15;x*=0x846CA68Bu;x^=x>>16;return x;}
static std::uint64_t rw(std::uint32_t t,int k,std::uint32_t s){return ((std::uint64_t)mix(6*t+2*k,s)<<32)|mix(6*t+2*k+1,s);}
static void fp(std::uint32_t f,std::uint32_t s,std::uint64_t*o){std::uint32_t d=mix(f,s^0x5BD1E995u)%4;for(int w=0;w<32;++w){std::uint32_t t=f*32+w;std::uint64_t r0=rw(t,0,s);
 if(d==2){o[w]=r0;continue;} std::uint64_t r1=rw(t,1,s); if(d==1)o[w]=r0&r1; else if(d==3)o[w]=r0|r1; else o[w]=r0&r1&rw(t,2,s);}}
struct H{std::uint32_t i;int c,u;};
static bool closer(const H&a,const H&b){long long l=(long long)a.c*b.u,r=(long long)b.c*a.u;if(l!=r)return l>r;return a.i<b.i;}
__attribute__((target("popcnt"))) int main(int argc,char**argv){long n=atol(argv[1]),q=atol(argv[2]),k=atol(argv[3]);std::uint32_t s=atol(argv[4]);
 std::vector<std::uint64_t> B(n*32),Q(q*32);std::vector<int> cnt(n);
 for(long i=0;i<n;++i){fp(i,s,&B[i*32]);int c=0;for(int w=0;w<32;++w)c+=pc(B[i*32+w]);cnt[i]=c;}
 for(long j=0;j<q;++j)fp(n+j,s,&Q[j*32]);
 unsigned long long sum=0; std::vector<H> hits(n);
 for(long j=0;j<q;++j){const std::uint64_t*a=&Q[j*32];int ca=0;for(int w=0;w<32;++w)ca+=pc(a[w]);
  for(long i=0;i<n;++i){const std::uint64_t*b=&B[i*32];int c=0;for(int w=0;w<32;++w)c+=pc(a[w]&b[w]);hits[i]={(std::uint32_t)i,c,ca+cnt[i]-c};}
  std::partial_sort(hits.begin(),hits.begin()+k,hits.end(),closer);
  for(long r=0;r<k;++r)sum+=(unsigned long long)(j*k+r+1)*(4096ull*(hits[r].i+1)+hits[r].c);}
 printf("{\"n\":%ld,\"q\":%ld,\"k\":%ld,\"checksum\":%llu}\n",n,q,k,sum);}
