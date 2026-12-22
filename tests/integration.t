use strict;
use warnings;
use Test::More;
use File::Temp qw(tempdir);
use File::Path qw(make_path);
use JSON::PP;
use FindBin;
use POSIX ();
chdir "$FindBin::Bin/.." or die $!;
my $tmp = tempdir(CLEANUP => 1);
my $client = "$tmp/bin";
make_path($client, "$tmp/project space");
my $file = "$tmp/run.json";
my $script = "$tmp/project space/launcher.sh";
my $registry = "$tmp/.local/state/gpu-dispatch/demo";
sub save {
    my ($path,$content) = @_;
    open my $fh,'>',$path or die "$path: $!";
    print {$fh} $content;
    close $fh or die $!;
}
sub readall {
    my ($path)=@_;
    open my $fh,'<',$path or die "$path: $!";
    local $/;
    return scalar(<$fh>) // '';
}
sub fake {
    my ($name,$body)=@_;
    save("$client/$name", "#!/bin/bash\nset -eu\n".$body);
    chmod 0700, "$client/$name" or die $!;
}
# Only these three executables are on the client's PATH. Never call real Slurm.
fake('scontrol', <<'SH');
case "$2" in
    config) printf 'ClusterName = demo\nMaxArraySize = 100\n' ;;
    nodes) echo 'Gres=gpu:a6000:8 GresUsed=gpu:a6000:2 State=MIXED CPUAlloc=8 CPUTot=128 AllocMem=0 RealMemory=200000 Partitions=gpu' ;;
    assoc_mgr) printf 'QOS=normal(1)\n GrpTRES=gres/gpu:a6000=8(6)\n' ;;
    *) exit 1 ;;
esac
SH
fake('squeue', <<'SH');
[[ -z "$QUEUE_ERROR" ]] || exit 7
printf '%s' "$QUEUE"
SH
fake('sbatch', <<'SH');
printf 'call\n' >> "$HOME/count"
printf '%s\n' "$@" > "$HOME/argv"
case "$REPLY" in
    timeout) exit 9 ;;
    strange) echo 'ambiguous' ;;
    *) echo '800;demo' ;;
esac
SH
save($script, <<'SH');
set -eu
printf '%s\n' "$DISPATCH_RUN_ID" "$DISPATCH_GPUS" "$DISPATCH_SLOT" "$1" > "$DISPATCH_CHECKPOINT_DIR/result"
exit "$2"
SH
my $run = decode_json(readall('examples/adaptive.json'));
$run->{task} = $script;
my $literal = 'x y $(echo should-not-expand) "ok"';
$run->{args} = [$literal, '0'];
sub set_run {
    $run->{run_id}=shift;
    save($file,encode_json($run));
}
sub count {
    return 0 unless -e "$tmp/count";
    return scalar(()=readall("$tmp/count") =~ /call/g);
}
my %client_env = (HOME=>$tmp, PATH=>$client, QUEUE=>'', QUEUE_ERROR=>'', REPLY=>'');
sub launch {
    my ($tag, $env, @cmd) = @_;
    my $pid = fork();
    die $! unless defined $pid;
    return $pid if $pid;
    %ENV = %$env;
    open STDOUT,'>',"$tmp/$tag.out" or die $!;
    open STDERR,'>',"$tmp/$tag.err" or die $!;
    exec { $cmd[0] } @cmd or POSIX::_exit(127);
}
sub finish {
    my ($pid)=@_;
    waitpid($pid,0);
    die "Child terminated by a signal" if $? & 127;
    return $? >> 8;
}
sub call {
    my ($verb,@args) = @_;
    return finish(launch('cmd',\%client_env,$^X,'src/slurm_gpu_dispatch/runtime/scheduler.pl',$verb,$file,@args));
}
sub result { return decode_json(readall("$tmp/cmd.out")) }
sub send_once { return call('submit','--confirm',$run->{run_id}) }
set_run('work');
is(call('plan'),0,'plan runs offline');
ok(!-d $registry,'preview creates no state');
is(call('observe'),0,'read-only sample');
is(result()->{gpu_room},2,'quota from live fixture');
is(call('check'),0,'clean preflight');
is(result()->{gpus},2,'adaptive choice');
isnt(call('submit'),0,'submit requires confirmation');
isnt(call('submit','--confirm','different'),0,'wrong confirmation');
isnt(call('submit','--confirm','work','--sample','examples/sample.json'),0,'cannot submit a historical observation');
{
    local $client_env{QUEUE} = "80|PENDING|normal|gpu:a6000:6|gpu|Resources|bash\n81|RUNNING|normal|gpu:a6000:4|gpu|None|zsh\n";
    is(send_once(),4,'interactive matches include non-selected sizes');
    is_deeply(result()->{conflicts},['80','81'],'all conflicts shown');
}
{
    local $client_env{QUEUE} = "82|RUNNING|other|gpu:b:1|other|None|gd-work\n";
    is(send_once(),4,'same run name blocks across QoS');
}
{
    local $client_env{QUEUE_ERROR} = 1;
    isnt(send_once(),0,'queue failure stops before claim');
}
{
    local $client_env{SBATCH_GRES} = 'gpu:other:3';
    isnt(send_once(),0,'inherited overrides blocked');
}
{
    local $run->{cluster}='different';
    set_run('work');
    isnt(send_once(),0,'cluster mismatch blocked');
}
{
    local $run->{items}=101;
    set_run('work');
    isnt(send_once(),0,'array checked against cluster limit');
}
is(count(),0,'no premature submission');
ok(!-d $registry, 'checks never claim a run');
set_run('work');
is(send_once(),0,'submission accepted') or diag readall("$tmp/cmd.err");
is(result()->{job_id},'800','parsable cluster reply');
is(readall("$registry/work/task.sh"),readall($script),'launcher pinned');
my $args = readall("$tmp/argv");
like($args,qr/^--gres=gpu:a6000:2$/m,'selected size delivered to sbatch');
like($args,qr/^\Q$literal\E$/m,'literal argument preserved');
is(send_once(),4,'repeat blocked after queue disappears');
is(count(),1,'one actual call');
$client_env{QUEUE} = "800|RUNNING|normal|gpu:a6000:2|gpu|None|gd-work\n";
is(call('status'),0,'status reads active job');
is(result()->{state},'IN_QUEUE','active job found');
$client_env{QUEUE} = '';
my %worker_env=(PATH=>'/usr/bin:/bin',HOME=>$tmp,SLURM_JOB_ID=>800,SLURM_ARRAY_TASK_ID=>3);
my @worker=('/bin/bash','src/slurm_gpu_dispatch/runtime/worker.sbatch',"$registry/work",'work','2',$literal);
is(finish(launch('worker',\%worker_env,@worker,9)),9,'worker preserves failure exit code');
my $checkpoints = "$registry/work/slots/3/checkpoints";
is(readall("$checkpoints/result"),"work\n2\n3\n$literal\n",'slot ID, width and arguments');
save("$checkpoints/old",'progress');
$worker_env{SLURM_RESTART_COUNT}=1;
is(finish(launch('worker',\%worker_env,@worker,0)),0,'retry handled');
is(readall("$checkpoints/old"),'progress','same checkpoint directory across restart');
is(call('status'),0,'status after leaving queue');
is(result()->{state},'LEFT_QUEUE','absence does not imply success');
like(result()->{slot_status}{3},qr/EXIT=0 .*restart=1/,'worker result reported');
delete $worker_env{SLURM_JOB_ID};
isnt(finish(launch('worker',\%worker_env,@worker,0)),0,'refuse direct execution');
for my $bad (qw(timeout strange)) {
    set_run($bad);
    local $client_env{REPLY}=$bad;
    isnt(send_once(),0,"unconfirmed $bad");
    is(send_once(),4,'no retry on ambiguous response');
    is(call('status'),0,'uncertain status query');
    is(result()->{state},'UNCONFIRMED','ambiguous state exposed');
}
is(count(),3,'no implicit retries');
set_run('race');
my @cmd = ($^X,'src/slurm_gpu_dispatch/runtime/scheduler.pl','submit',$file,'--confirm','race');
my @pids = map { launch("child-$_",\%client_env,@cmd) } 1..6;
my @codes = map { finish($_) } @pids;
is(scalar(grep { $_ == 0 } @codes),1,'exactly one concurrent winner');
is(count(),4,'one extra scheduler call for six concurrent attempts');
done_testing;
