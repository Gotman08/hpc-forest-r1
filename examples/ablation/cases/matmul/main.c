#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Produit de matrices denses n x n, en double, sur un seul cœur.
   Les valeurs sont entières et petites : toute somme reste exacte,
   quel que soit l'ordre des additions. */
static void multiply(const double *a, const double *b, double *c, int n) {
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < n; ++j) {
            double sum = 0.0;
            for (int k = 0; k < n; ++k)
                sum += a[i * n + k] * b[k * n + j];
            c[i * n + j] = sum;
        }
}

int main(int argc, char **argv) {
    if (argc < 2 || argc > 5) return 2;
    const int n = atoi(argv[1]);
    const int seed = argc > 2 ? atoi(argv[2]) : 17;
    const int repeats = argc > 3 ? atoi(argv[3]) : 1;
    const int full = argc > 4 && strcmp(argv[4], "full") == 0;
    if (n < 1 || n > 2048 || repeats < 1 || repeats > 100 || seed < 0 || seed > 100000) return 2;
    if (argc > 4 && !full) return 2;
    const size_t bytes = (size_t)n * n * sizeof(double);
    double *a = malloc(bytes), *b = malloc(bytes), *c = malloc(bytes);
    if (!a || !b || !c) { free(a); free(b); free(c); return 3; }
    for (int i = 0; i < n; ++i)
        for (int j = 0; j < n; ++j) {
            a[i * n + j] = (double)((i * 17 + j * 3 + seed) % 13 - 6);
            b[i * n + j] = (double)((i * 5 + j * 11 + seed * 2) % 17 - 8);
        }
    for (int repeat = 0; repeat < repeats; ++repeat) {
        memset(c, 0, bytes);
        multiply(a, b, c, n);
    }
    double checksum = 0;
    for (long i = 0; i < (long)n * n; ++i) checksum += c[i] * (double)(1 + i % 7);
    printf("{\"n\":%d,\"checksum\":%.0f", n, checksum);
    if (full) {
        printf(",\"matrix\":[");
        for (long i = 0; i < (long)n * n; ++i) printf("%s%.0f", i ? "," : "", c[i]);
        printf("]");
    }
    printf("}\n");
    free(a); free(b); free(c);
    return 0;
}
