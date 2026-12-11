#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Équation de la chaleur 2D, différences finies explicites, un seul cœur.
   Grille n x n en double, bords fixes (Dirichlet), r = 0.2.
   Le champ initial vient d'un hachage 32 bits de la position. */
static uint32_t mix(uint32_t t, uint32_t seed) {
    uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

static double get(const double *u, int n, int i, int j) {
    if (i < 0 || i >= n || j < 0 || j >= n) return 0.0;
    return u[i * n + j];
}

static void step(const double *u, double *next, int n) {
    const double r = 0.2;
    for (int j = 0; j < n; ++j)
        for (int i = 0; i < n; ++i) {
            if (i == 0 || j == 0 || i == n - 1 || j == n - 1) {
                next[i * n + j] = get(u, n, i, j);
                continue;
            }
            double c = get(u, n, i, j);
            double lap = get(u, n, i - 1, j) + get(u, n, i + 1, j)
                       + get(u, n, i, j - 1) + get(u, n, i, j + 1) - 4.0 * c;
            next[i * n + j] = c + r * lap;
        }
}

int main(int argc, char **argv) {
    if (argc < 4 || argc > 5) return 2;
    char *end;
    long n = strtol(argv[1], &end, 10); if (*end || end == argv[1]) return 2;
    long steps = strtol(argv[2], &end, 10); if (*end || end == argv[2]) return 2;
    long seed = strtol(argv[3], &end, 10); if (*end || end == argv[3]) return 2;
    const int full = argc == 5 && strcmp(argv[4], "full") == 0;
    if (argc == 5 && !full) return 2;
    if (n < 3 || n > 4096 || steps < 0 || steps > 10000 || seed < 0 || seed > 1000000) return 2;
    const size_t count = (size_t)n * n;
    double *u = malloc(count * sizeof *u), *next = malloc(count * sizeof *next);
    if (!u || !next) { free(u); free(next); return 3; }
    for (size_t t = 0; t < count; ++t)
        u[t] = (double)(mix((uint32_t)t, (uint32_t)seed) % 1001u) / 1000.0;
    for (long s = 0; s < steps; ++s) {
        step(u, next, (int)n);
        for (size_t t = 0; t < count; ++t) u[t] = next[t];
    }
    double sum = 0.0, sumsq = 0.0;
    for (int j = 0; j < n; ++j)
        for (int i = 0; i < n; ++i) {
            double v = get(u, (int)n, i, j);
            sum += v;
            sumsq += v * v;
        }
    printf("{\"n\":%ld,\"steps\":%ld,\"sum\":%.17g,\"sumsq\":%.17g,\"center\":%.17g",
           n, steps, sum, sumsq, u[(n / 2) * n + n / 2]);
    if (full) {
        printf(",\"field\":[");
        for (size_t t = 0; t < count; ++t) printf("%s%.17g", t ? "," : "", u[t]);
        printf("]");
    }
    printf("}\n");
    free(u); free(next);
    return 0;
}
