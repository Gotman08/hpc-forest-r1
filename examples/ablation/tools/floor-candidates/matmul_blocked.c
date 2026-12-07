#pragma GCC optimize("O3,unroll-loops")
#pragma GCC target("avx2,fma")
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Produit de matrices denses n x n, en double, sur un seul cœur.
   A et B viennent d'un hachage 32 bits : aucune structure à exploiter.
   Les valeurs sont entières et petites : toute somme reste exacte,
   quel que soit l'ordre des additions. */
static uint32_t mix(uint32_t t, uint32_t seed) {
    uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

static void multiply(const double *restrict a, const double *restrict b, double *restrict c, int n) {
    memset(c, 0, (size_t)n * n * sizeof *c);
    enum { BI = 32, BK = 256, BJ = 512 };
    for (int jj = 0; jj < n; jj += BJ) {
        const int je = jj + BJ < n ? jj + BJ : n;
        for (int kk = 0; kk < n; kk += BK) {
            const int ke = kk + BK < n ? kk + BK : n;
            for (int ii = 0; ii < n; ii += BI) {
                const int ie = ii + BI < n ? ii + BI : n;
                for (int i = ii; i < ie; ++i) {
                    double *restrict ci = c + (size_t)i * n;
                    for (int k = kk; k < ke; ++k) {
                        const double aik = a[(size_t)i * n + k];
                        const double *restrict bk = b + (size_t)k * n;
                        for (int j = jj; j < je; ++j) ci[j] += aik * bk[j];
                    }
                }
            }
        }
    }
}

int main(int argc, char **argv) {
    if (argc < 3 || argc > 4) return 2;
    const int n = atoi(argv[1]);
    const long seed = atol(argv[2]);
    const int full = argc == 4 && strcmp(argv[3], "full") == 0;
    if (n < 1 || n > 2048 || seed < 0 || seed > 1000000) return 2;
    if (argc == 4 && !full) return 2;
    const size_t count = (size_t)n * n;
    double *a = malloc(count * sizeof *a), *b = malloc(count * sizeof *b), *c = malloc(count * sizeof *c);
    if (!a || !b || !c) { free(a); free(b); free(c); return 3; }
    for (size_t t = 0; t < count; ++t) {
        a[t] = (double)((int)(mix((uint32_t)t, (uint32_t)seed) % 13u) - 6);
        b[t] = (double)((int)(mix((uint32_t)t, (uint32_t)seed + 1000003u) % 17u) - 8);
    }
    multiply(a, b, c, n);
    int64_t checksum = 0;
    for (size_t t = 0; t < count; ++t) {
        const int64_t v = (int64_t)c[t];
        checksum += v * v * (int64_t)(1 + t % 7);
    }
    printf("{\"n\":%d,\"checksum\":%lld", n, (long long)checksum);
    if (full) {
        printf(",\"matrix\":[");
        for (size_t t = 0; t < count; ++t) printf("%s%lld", t ? "," : "", (long long)c[t]);
        printf("]");
    }
    printf("}\n");
    free(a); free(b); free(c);
    return 0;
}
