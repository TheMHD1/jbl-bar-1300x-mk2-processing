/* Read a second, bounded channel presentation of the current soundtrack.
 * The program never opens an audio device and never writes to the HDMI stream.
 * Only scalar statistics and relative band powers can reach stdout. */
#include "../dsp-lab/blocks.h"
#include "stage/stage.h"
#include "spectrum.h"
#include <grp.h>
#include <sys/resource.h>
#include <sys/types.h>
#ifdef LAB_QEMU
#include "build/clock_for_emulator.h"
#endif

typedef struct {
    void *so,*ctx;
    void *(*init)(int,int,int,int,int);
    int (*process)(const int32_t *,int32_t *,void *,int);
    int (*param)(void *,unsigned,const void *);
    void (*release)(void *);
} StockVoice;

static int prepare(StockVoice *v, float inverse) {
    v->init=dlsym(v->so,"InitEffect_Voc");
    v->process=dlsym(v->so,"Process_Voc");
    v->param=dlsym(v->so,"SetParam_Voc");
    v->release=dlsym(v->so,"Deallocate_Voc");
    Dl_info info;
    if(!v->init||!v->process||!v->param||!v->release||!dladdr(v->init,&info)||
        (uintptr_t)v->init-(uintptr_t)info.dli_fbase!=0xf5bc) return 0;
#ifdef LAB_QEMU
    if(!setup_lab_clock(v->so,(uintptr_t)info.dli_fbase))return 0;
#endif
    v->ctx=v->init(32,LANES,LANES,1,48000);
    int enabled=1;
    return v->ctx&&!v->param(v->ctx,0x10010050,&enabled)&&!v->param(v->ctx,0x10010130,&inverse);
}

static int argument(char *s) {
    if(!s||!*s||strlen(s)>2)return -1;
    int result=0;
    for(;*s;s++){if(*s<'0'||*s>'9')return -1; result=result*10+*s-'0';}
    return result;
}

static int32_t input[N*LANES],stock[FFT_N*LANES],target[FFT_N*LANES];
static float incoming[N*12];
static double evidence[POINTS],weighted_delta[POINTS];
static int active,windows;
static double peak,raw_energy,program_log,rear_log,voice_base,voice_target;
static int measured,voice_count;
static float most_program=1.f,most_rear=1.f;

static void measure(unsigned used,unsigned back,float inverse) {
    float a[POINTS],b[POINTS];
    windows++;
    for(int ch=0;ch<LANES;ch++) {
        if(!(used&(1u<<ch)))continue;
        band_energy(stock,ch,inverse,a);
        band_energy(target,ch,inverse,b);
        const double importance=(back&(1u<<ch))?1.65:ch==2?1.3:1.;
        for(int j=0;j<POINTS;j++) {
            if(a[j]<1e-8f||b[j]<1e-11f)continue;
            double confidence=importance*sqrt(sqrt((double)a[j]));
            double diff=10.*log10((double)b[j]/a[j]);
            evidence[j]+=confidence;
            weighted_delta[j]+=confidence*fmin(6.,fmax(-6.,diff));
        }
    }
}

int main(int argc,char **argv) {
    if(argc!=5)return 2;
    int channels=argument(argv[1]),step=argument(argv[2]),voice=argument(argv[3]),rear=argument(argv[4]);
    if((channels!=6&&channels!=8&&channels!=10&&channels!=12)||
       step<1||step>32||voice<0||voice>1||rear<0||rear>1)return 2;
    struct rlimit core={0,0}; setrlimit(RLIMIT_CORE,&core);
    int output=dup(STDOUT_FILENO);
    if(output<0||dup2(STDERR_FILENO,STDOUT_FILENO)<0)return 3;
    FILE *result=fdopen(output,"w");
    if(!result)return 3;
    // File names refer solely to our pinned private link directory.
    StockVoice original={0};
    void *mk2=dlopen("libharman_dsp_prepp.so",RTLD_NOW|RTLD_LOCAL);
    if(voice)original.so=dlopen("libharman_voc.so",RTLD_NOW|RTLD_LOCAL);
    if(!mk2||(voice&&!original.so)) return 4;
    if(geteuid()==0 && (setgroups(0,NULL)||setgid(65534)||setuid(65534))) return 5;
    const float gain=expf(.115129255f*volume_db[step]), inverse=1.f/gain;
    if(voice&&!prepare(&original,inverse))return 6;

    // FFmpeg order, not raw HDMI wire order. For a 5.1 program the only
    // surround pair is an estimate of what will feed the undocked speakers.
    static const int five[]={0,1,2,3,8,9};
    static const int seven[]={0,1,2,3,10,11,8,9,12,13,14,15};
    const int *slot=channels==6?five:seven;
    unsigned used=0;
    for(int c=0;c<channels;c++) if(c!=3)used|=1u<<slot[c];
    const unsigned back=rear?(channels==6?0x300u:(used&0xcc00u)):0;
    PostRenderConfig config={.program_mask=used,.lfe_mask=8,.center_mask=4,.rear_mask=back,
        .unknown_mask=(uint16_t)~(used|8u),
        .flags=POST_RENDER_DETAIL|(voice?POST_RENDER_VOICE:0)|
            (rear?(POST_RENDER_REAR_DETAIL|POST_RENDER_REAR_CLARITY):0)};
    PostRender *effect=NULL;
    if(post_render_open(&effect,&config))return 7;
    tables();
    unsigned frames=0,idx=0,blocks=0;
    while(1){
        size_t got=fread(incoming,sizeof(float),(size_t)N*channels,stdin);
        if(!got)break;
        if(got%channels||got>sizeof(incoming)/sizeof(*incoming)||frames>=48000*32)return 8;
        const unsigned count=got/channels;
        frames+=count;
        if(count!=N)break;   // Measurement only, never manufacture a partial 16-channel period.
        double e=0.,center=0.;
        for(int i=0;i<N;i++)for(int c=0;c<channels;c++) {
            float x=incoming[i*channels+c];
            if(!isfinite(x)||fabsf(x)>8.f)return 8;
            peak=fmax(peak,fabsf(x));
            if(c!=3)e+=(double)x*x;
            if(c==2)center+=(double)x*x;
            input[i*LANES+slot[c]]=(int32_t)lrint(fmin(2147483647.,fmax(-2147483648.,(double)x*gain*2147483648.)));
        }
        int32_t *old=stock+idx*LANES,*now=target+idx*LANES;
        if(voice) {
            if(original.process(input,old,original.ctx,N))return 9;
        } else memcpy(old,input,sizeof(input));
        memcpy(now,input,sizeof(input));
        if(post_render_process(effect,now,sizeof(input),gain))return 10;
        PostRenderStats s=post_render_stats(effect);
        if(s.detail_step!=(unsigned)step)return 11;
        raw_energy+=e;
        if(e>1.e-7*N) {
            active++;
            if(blocks>=48) {
                program_log+=20.*log10(s.program_detail_gain);
                rear_log+=20.*log10(fmaxf(s.program_detail_gain,s.rear_detail_gain));
                most_program=fmaxf(most_program,s.program_detail_gain);
                most_rear=fmaxf(most_rear,fmaxf(s.program_detail_gain,s.rear_detail_gain));
                measured++;
            }
        }
        if(center>1.e-7*N&&blocks>=48) {
            voice_count++;
            for(int i=0;i<N;i++){
                double x=old[i*LANES+2]*0x1p-31,y=now[i*LANES+2]*0x1p-31/s.program_detail_gain;
                voice_base+=x*x;
                voice_target+=y*y;
            }
        }
        for(int i=0;i<N;i++)if(now[i*LANES+3]!=input[i*LANES+3])return 12;
        ++blocks;
        idx+=N;
        if(idx==FFT_N) {
            if(blocks>=64 && (blocks%16)==0)measure(used,back,inverse);
            idx=0;
        }
    }
    if(ferror(stdin))return 13;
    post_render_close(effect);
    if(voice){original.release(original.ctx);dlclose(original.so);}
    dlclose(mk2);
    fprintf(result,"{\"frames\":%u,\"blocks\":%u,\"active\":%d,\"windows\":%d,\"channels\":%d,\"step\":%d,",frames,blocks,active,windows,channels,step);
    fprintf(result,"\"voice\":%d,\"rear\":%d,\"peak_db\":%.3f,\"rms_db\":%.3f,",voice,rear,
            20*log10(fmax(1e-7,peak)),10*log10(fmax(1e-14,raw_energy/fmax(1.,(double)blocks*N*(channels-1)))));
    fprintf(result,"\"detail_db\":%.4f,\"rear_db\":%.4f,\"max_detail_db\":%.4f,\"max_rear_db\":%.4f,",program_log/fmax(1,measured),rear_log/fmax(1,measured),
            20.*log10(most_program),20.*log10(most_rear));
    fprintf(result,"\"center_comparison_db\":%.4f,\"center_blocks\":%d,\"delta\":[",
            voice_count&&voice_base&&voice_target?10*log10(voice_target/voice_base):0.,voice_count);
    for(int i=0;i<POINTS;i++)fprintf(result,"%s%.5f",i?",":"",evidence[i]>0?weighted_delta[i]/evidence[i]:0.);
    fprintf(result,"],\"weight\":[");
    for(int i=0;i<POINTS;i++)fprintf(result,"%s%.5f",i?",":"",evidence[i]);
    fprintf(result,"]}\n");
    return fclose(result)!=0;
}
