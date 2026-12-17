#define _GNU_SOURCE
#include <dlfcn.h>
#include <math.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

enum {
    FRAMES = 256,
    SOURCE_CHANNELS = 6,
    NATIVE_CHANNELS = 16,
    RATE = 48000,
};

extern void *InitEffect_Voc(int bits, int in_channels, int out_channels, int mode, int sample_rate);
extern int SetParam_Voc(void *context, unsigned parameter, const void *value);
extern int Process_Voc(const int32_t *input, int32_t *output, void *context, int frames);
extern void Deallocate_Voc(void *context);
extern int fftwf_have_simd_neon(void);

static uintptr_t voc_base;
static volatile sig_atomic_t counter_traps;

/* QEMU user mode does not expose the ARM virtual counter that FFTW times plans with. */
static void emulate_fftw_counter(int signal, siginfo_t *info, void *opaque)
{
    ucontext_t *state = opaque;
    const uintptr_t pc = (uintptr_t)info->si_addr;
    const uintptr_t offset = pc - voc_base;
    struct timespec now;
    if (signal != SIGILL || pc != (uintptr_t)state->uc_mcontext.arm_pc ||
        (offset != 0x1b13c && offset != 0x1b308) || clock_gettime(CLOCK_MONOTONIC, &now) != 0) {
        _exit(132);
    }
    const uint64_t ticks = (uint64_t)now.tv_sec * 24000000u + (uint64_t)now.tv_nsec * 3u / 125u;
    if (offset == 0x1b13c) {
        state->uc_mcontext.arm_ip = (uint32_t)ticks;
        state->uc_mcontext.arm_r9 = ticks >> 32;
    } else {
        state->uc_mcontext.arm_lr = (uint32_t)ticks;
        state->uc_mcontext.arm_fp = ticks >> 32;
    }
    state->uc_mcontext.arm_pc += 4;
    ++counter_traps;
}

static int32_t pcm32(float input)
{
    const double value = (double)input * 2147483648.0;
    return (int32_t)fmin(2147483647.0, fmax(-2147483648.0, nearbyint(value)));
}

int main(int argc, char **argv)
{
    if (argc != 3 || (argv[1][0] != '0' && argv[1][0] != '1') || argv[1][1]) {
        return 1;
    }
    const unsigned enabled = argv[1][0] == '1';
    char *end;
    const float attenuation_db = strtof(argv[2], &end);
    if (end == argv[2] || *end || !isfinite(attenuation_db) || attenuation_db < -60 || attenuation_db > 0) {
        return 1;
    }
    const float inverse_volume = powf(10.0f, -attenuation_db / 20.0f);

    /* The stock library prints diagnostics to stdout. Keep them outside the PCM stream. */
    const int pcm_fd = dup(STDOUT_FILENO);
    if (pcm_fd < 0 || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) {
        return 2;
    }
    FILE *pcm = fdopen(pcm_fd, "wb");
    if (!pcm) {
        return 2;
    }

    Dl_info library;
    void *entry = dlsym(RTLD_DEFAULT, "InitEffect_Voc");
    if (!entry || !dladdr(entry, &library) || (uintptr_t)entry - (uintptr_t)library.dli_fbase != 0xf5bc) {
        return 3;
    }
    voc_base = (uintptr_t)library.dli_fbase;
    /* The stock NEON probe temporarily installs a one-argument SIGILL handler. */
    if (!fftwf_have_simd_neon()) {
        return 3;
    }
    struct sigaction action = {.sa_sigaction = emulate_fftw_counter, .sa_flags = SA_SIGINFO};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGILL, &action, NULL) != 0) {
        return 3;
    }

    void *context = InitEffect_Voc(32, NATIVE_CHANNELS, NATIVE_CHANNELS, 1, RATE);
    if (!context) {
        return 3;
    }
    if (SetParam_Voc(context, 0x10010050, &enabled) || SetParam_Voc(context, 0x10010130, &inverse_volume)) {
        Deallocate_Voc(context);
        return 4;
    }

    static const int slot[SOURCE_CHANNELS] = {0, 1, 2, 3, 6, 7};
    float samples[FRAMES * SOURCE_CHANNELS];
    int32_t input[FRAMES * NATIVE_CHANNELS] = {0};
    int32_t output[FRAMES * NATIVE_CHANNELS];
    size_t count;
    int result = 0;
    while ((count = fread(samples, sizeof(float), FRAMES * SOURCE_CHANNELS, stdin)) > 0) {
        if (count % SOURCE_CHANNELS) {
            result = 5;
            break;
        }
        const size_t frames = count / SOURCE_CHANNELS;
        for (size_t i = 0; i < count; ++i) {
            if (!isfinite(samples[i]) || fabsf(samples[i]) > 1.0f) {
                result = 5;
                break;
            }
            input[(i / SOURCE_CHANNELS) * NATIVE_CHANNELS + slot[i % SOURCE_CHANNELS]] =
                pcm32(samples[i] / inverse_volume);
        }
        if (result || Process_Voc(input, output, context, (int)frames)) {
            result = result ? result : 6;
            break;
        }
        for (size_t i = 0; i < count; ++i) {
            samples[i] = (float)output[(i / SOURCE_CHANNELS) * NATIVE_CHANNELS + slot[i % SOURCE_CHANNELS]] *
                         (inverse_volume / 2147483648.0f);
        }
        if (fwrite(samples, sizeof(float), count, pcm) != count) {
            result = 7;
            break;
        }
    }
    Deallocate_Voc(context);
    fprintf(stderr, "FFTW timer substitutions: %d\n", (int)counter_traps);
    const int output_error = fclose(pcm);
    return result ? result : (ferror(stdin) || output_error);
}
