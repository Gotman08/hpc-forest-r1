#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const double PI = 3.14159265358979323846;

/* Équation de Kepler pour n orbites : anomalie excentrique E, puis anomalie vraie.
   Anomalie moyenne et excentricité viennent d'un hachage 32 bits. Un seul cœur. */
static uint32_t mix(uint32_t t, uint32_t seed) {
    uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

/* Méthode de Newton, départ en pi : elle converge pour toute excentricité < 1. */
static double eccentric_anomaly(double M, double e) {
    double E = PI;
    for (int k = 0; k < 64; ++k) {
        const double d = (E - e * sin(E) - M) / (1.0 - e * cos(E));
        E -= d;
        if (fabs(d) < 1e-15) break;
    }
    return E;
}

static double true_anomaly(double E, double e) {
    return 2.0 * atan2(sqrt(1.0 + e) * sin(E / 2.0), sqrt(1.0 - e) * cos(E / 2.0));
}

static int number(const char *text, long low, long high, long *value) {
    char *end;
    if (!*text) return 0;
    *value = strtol(text, &end, 10);
    return *end == 0 && *value >= low && *value <= high;
}

int main(int argc, char **argv) {
    long n, seed;
    if (argc < 3 || argc > 4) return 2;
    if (!number(argv[1], 1, 8388608, &n) || !number(argv[2], 0, 1000000, &seed)) return 2;
    const int full = argc == 4 && strcmp(argv[3], "full") == 0;
    if (argc == 4 && !full) return 2;
    double *E = malloc((size_t)n * sizeof *E), *nu = malloc((size_t)n * sizeof *nu);
    if (!E || !nu) { free(E); free(nu); return 3; }
    for (long i = 0; i < n; ++i) {
        const double M = 2.0 * PI * ((double)mix((uint32_t)(2 * i), (uint32_t)seed) / 4294967296.0);
        const double e = 0.99 * ((double)mix((uint32_t)(2 * i + 1), (uint32_t)seed) / 4294967296.0);
        E[i] = eccentric_anomaly(M, e);
        nu[i] = true_anomaly(E[i], e);
    }
    double sum_E = 0.0, sum_nu = 0.0, weighted = 0.0;
    for (long i = 0; i < n; ++i) {
        sum_E += E[i];
        sum_nu += nu[i];
        weighted += (E[i] + nu[i]) * (double)(1 + i % 7);
    }
    printf("{\"n\":%ld,\"sum_E\":%.17g,\"sum_nu\":%.17g,\"weighted\":%.17g", n, sum_E, sum_nu, weighted);
    if (full) {
        printf(",\"E\":[");
        for (long i = 0; i < n; ++i) printf("%s%.17g", i ? "," : "", E[i]);
        printf("],\"nu\":[");
        for (long i = 0; i < n; ++i) printf("%s%.17g", i ? "," : "", nu[i]);
        printf("]");
    }
    printf("}\n");
    free(E); free(nu);
    return 0;
}
