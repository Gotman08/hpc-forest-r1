// Témoin de plancher pour kepler : départ de Danby, itérations de Halley, sincos. Sans option full.
#define _GNU_SOURCE
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
static const double PI = 3.14159265358979323846;
static uint32_t mix(uint32_t t, uint32_t seed) {
    uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du; x ^= x >> 15; x *= 0x846CA68Bu; x ^= x >> 16; return x;}
int main(int argc,char**argv){long n=atol(argv[1]);uint32_t seed=atol(argv[2]);double sE=0,sN=0,w=0;
for(long i=0;i<n;++i){double M=2.0*PI*((double)mix(2*i,seed)/4294967296.0),e=0.99*((double)mix(2*i+1,seed)/4294967296.0);
 double s,c; double E=M+e*sin(M)*(1.0+e*cos(M)); if(e>0.8)E=PI;
 for(int k=0;k<6;++k){sincos(E,&s,&c);double f=E-e*s-M,fp=1-e*c,fpp=e*s;double d=f/(fp-0.5*f*fpp/fp);E-=d;if(fabs(d)<1e-15)break;}
 double h=E/2;sincos(h,&s,&c);double nu=2.0*atan2(sqrt(1+e)*s,sqrt(1-e)*c);sE+=E;sN+=nu;w+=(E+nu)*(double)(1+i%7);}
printf("{\"n\":%ld,\"sum_E\":%.17g,\"sum_nu\":%.17g,\"weighted\":%.17g}\n",n,sE,sN,w);}
