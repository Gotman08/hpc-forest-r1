// Problème à N corps gravitationnel, saut de grenouille (kick-drift-kick), un seul cœur.
// G = 1, adoucissement eps^2 = 0.01, pas dt = 0.001. Conditions initiales hachées.
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace {

std::uint32_t mix(std::uint32_t t, std::uint32_t seed) {
    std::uint32_t x = t * 0x9E3779B1u ^ seed * 0x85EBCA77u;
    x ^= x >> 16; x *= 0x7FEB352Du;
    x ^= x >> 15; x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

struct Vec3 {
    double x = 0, y = 0, z = 0;
};

struct Body {
    Vec3 position;
    Vec3 velocity;
    double mass = 1;
};

const double kSoftening = 0.01;
const double kStep = 0.001;

std::vector<Vec3> accelerations(const std::vector<Body>& bodies) {
    std::vector<Vec3> result(bodies.size());
    for (std::size_t i = 0; i < bodies.size(); ++i) {
        for (std::size_t j = 0; j < bodies.size(); ++j) {
            if (i == j) continue;
            Vec3 d{bodies[j].position.x - bodies[i].position.x,
                   bodies[j].position.y - bodies[i].position.y,
                   bodies[j].position.z - bodies[i].position.z};
            double r2 = d.x * d.x + d.y * d.y + d.z * d.z + kSoftening;
            double scale = bodies[j].mass / std::pow(r2, 1.5);
            result[i].x += d.x * scale;
            result[i].y += d.y * scale;
            result[i].z += d.z * scale;
        }
    }
    return result;
}

double energy(const std::vector<Body>& bodies) {
    double kinetic = 0, potential = 0;
    for (const Body& b : bodies)
        kinetic += 0.5 * b.mass * (b.velocity.x * b.velocity.x + b.velocity.y * b.velocity.y
                                   + b.velocity.z * b.velocity.z);
    for (std::size_t i = 0; i < bodies.size(); ++i)
        for (std::size_t j = i + 1; j < bodies.size(); ++j) {
            double dx = bodies[j].position.x - bodies[i].position.x;
            double dy = bodies[j].position.y - bodies[i].position.y;
            double dz = bodies[j].position.z - bodies[i].position.z;
            potential -= bodies[i].mass * bodies[j].mass / std::sqrt(dx * dx + dy * dy + dz * dz + kSoftening);
        }
    return kinetic + potential;
}

bool parse(const char* text, long low, long high, long& value) {
    char* end = nullptr;
    value = std::strtol(text, &end, 10);
    return *text && !*end && value >= low && value <= high;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 4 || argc > 5) return 2;
    long n, steps, seed;
    if (!parse(argv[1], 2, 20000, n) || !parse(argv[2], 0, 1000, steps) || !parse(argv[3], 0, 1000000, seed))
        return 2;
    const bool full = argc == 5 && std::string(argv[4]) == "full";
    if (argc == 5 && !full) return 2;
    std::vector<Body> bodies(n);
    const std::uint32_t s = static_cast<std::uint32_t>(seed);
    for (long i = 0; i < n; ++i) {
        const std::uint32_t t = static_cast<std::uint32_t>(i);
        bodies[i].position = {mix(3 * t, s) % 2000001u / 1e6 - 1.0, mix(3 * t + 1, s) % 2000001u / 1e6 - 1.0,
                              mix(3 * t + 2, s) % 2000001u / 1e6 - 1.0};
        bodies[i].velocity = {mix(3 * t, s + 7) % 2001u / 1e4 - 0.1, mix(3 * t + 1, s + 7) % 2001u / 1e4 - 0.1,
                              mix(3 * t + 2, s + 7) % 2001u / 1e4 - 0.1};
        bodies[i].mass = 1.0 + mix(t, s + 13) % 100u / 100.0;
    }
    const double initial = energy(bodies);
    std::vector<Vec3> acc = accelerations(bodies);
    for (long step = 0; step < steps; ++step) {
        for (long i = 0; i < n; ++i) {
            bodies[i].velocity.x += 0.5 * kStep * acc[i].x;
            bodies[i].velocity.y += 0.5 * kStep * acc[i].y;
            bodies[i].velocity.z += 0.5 * kStep * acc[i].z;
            bodies[i].position.x += kStep * bodies[i].velocity.x;
            bodies[i].position.y += kStep * bodies[i].velocity.y;
            bodies[i].position.z += kStep * bodies[i].velocity.z;
        }
        acc = accelerations(bodies);
        for (long i = 0; i < n; ++i) {
            bodies[i].velocity.x += 0.5 * kStep * acc[i].x;
            bodies[i].velocity.y += 0.5 * kStep * acc[i].y;
            bodies[i].velocity.z += 0.5 * kStep * acc[i].z;
        }
    }
    const double final_energy = energy(bodies);
    double px = 0, py = 0, pz = 0, spread = 0;
    for (const Body& b : bodies) {
        px += b.mass * b.velocity.x;
        py += b.mass * b.velocity.y;
        pz += b.mass * b.velocity.z;
        spread += std::fabs(b.position.x) + std::fabs(b.position.y) + std::fabs(b.position.z);
    }
    std::printf("{\"n\":%ld,\"steps\":%ld,\"initial_energy\":%.17g,\"energy\":%.17g,"
                "\"momentum\":[%.17g,%.17g,%.17g],\"spread\":%.17g",
                n, steps, initial, final_energy, px, py, pz, spread);
    if (full) {
        std::printf(",\"state\":[");
        for (long i = 0; i < n; ++i) {
            const Body& b = bodies[i];
            std::printf("%s%.17g,%.17g,%.17g,%.17g,%.17g,%.17g", i ? "," : "", b.position.x, b.position.y,
                        b.position.z, b.velocity.x, b.velocity.y, b.velocity.z);
        }
        std::printf("]");
    }
    std::printf("}\n");
    return 0;
}
