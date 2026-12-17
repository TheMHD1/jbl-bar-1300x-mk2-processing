#ifndef JBL_SPECTRUM_H
#define JBL_SPECTRUM_H

/* Self-contained energy meter. The inputs and the transforms stay on the player.
 * A bin is 48000 / 2048 Hz. Each reported band covers nearby FFT bins, so
 * there are no holes between the measurement points. */
#include <math.h>
#include <stdint.h>
#include <string.h>

enum { FFT_N = 2048, POINTS = 20, LANES = 16 };
static const int bins[POINTS] = {1,2,3,4,5,6,8,11,15,21,30,43,60,85,121,171,241,341,426,512};
static int reversed[FFT_N], band[FFT_N/2];
static float cosine[FFT_N/2], sine[FFT_N/2], weights[FFT_N];
static float re[FFT_N], im[FFT_N];

static void tables(void) {
    for (int i=0; i<FFT_N; i++) {
        int v=i, r=0;
        for(int n=FFT_N;n>1;n>>=1) {r=(r<<1)|(v&1);v>>=1;}
        reversed[i]=r;
        double arg=2.*M_PI*i/FFT_N;
        weights[i]=0.5f-0.5f*(float)cos(arg);
        if (i<FFT_N/2) {
            cosine[i]=(float)cos(arg); sine[i]=(float)-sin(arg);
            int j=0;
            while(j+1<POINTS && i*i>bins[j]*bins[j+1]) j++;
            band[i]=j;
        }
    }
}

static void band_energy(const int32_t *data, int lane, float undo_volume, float *power) {
    memset(power,0,sizeof(float)*POINTS);
    memset(im,0,sizeof(im));
    const float scale=undo_volume*(0x1p-31f/FFT_N);
    for(int j=0;j<FFT_N;j++)re[reversed[j]]=data[j*LANES+lane]*weights[j]*scale;
    for(int n=2;n<=FFT_N;n*=2) {
        const int half=n/2;
        for(int start=0;start<FFT_N;start+=n) {
            for(int j=0,g=0;j<half;j++,g+=FFT_N/n) {
                const int a=start+j,b=a+half;
                float x=cosine[g]*re[b]-sine[g]*im[b];
                float y=cosine[g]*im[b]+sine[g]*re[b];
                re[b]=re[a]-x; im[b]=im[a]-y;
                re[a]+=x; im[a]+=y;
            }
        }
    }
    // Sum positive-frequency energy through 14 kHz and normalize Hann power.
    for(int i=1;i<=597;i++)power[band[i]]+=(re[i]*re[i]+im[i]*im[i])*(16.f/3.f);
}
#endif
