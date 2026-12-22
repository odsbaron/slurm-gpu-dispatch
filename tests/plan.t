use strict;
use warnings;
use Test::More;
use JSON::PP;
use FindBin;
chdir "$FindBin::Bin/.." or die $!;
require './src/slurm_gpu_dispatch/runtime/scheduler.pl';

sub pick {
    my ($file) = @_;
    return validate(decode_json(slurp("examples/$file.json")));
}
my $c = pick('adaptive');
my $nodes = <<'NODES';
NodeName=n1 CPUAlloc=16 CPUTot=128 RealMemory=196608 AllocMem=65536 Gres=gpu:A6000:8(S:0-1) GresUsed=gpu:A6000:1(IDX:3) State=MIXED Partitions=other,gpu
NodeName=n2 CPUAlloc=0 CPUTot=128 RealMemory=196608 AllocMem=0 Gres=gpu:A6000:8 GresUsed=gpu:A6000:0(IDX:N/A) State=IDLE+DRAIN Partitions=gpu
NodeName=n3 CPUAlloc=0 CPUTot=128 RealMemory=196608 AllocMem=0 Gres=gpu:A6000:8 GresUsed=gpu:A6000:0 State=IDLE Partitions=other
NODES
my $qos = <<'QOS';
QOS=regular(3)
    GrpTRES=gres/gpu:a6000=90(1)
QOS=normal(4)
    GrpTRES=cpu=N(5),gres/gpu=20(14),gres/gpu:A6000=10(8)
QOS=other(5)
    GrpTRES=gres/gpu:a6000=20(20)
QOS
my $s = capacity($c, $nodes, $qos, 100);
is_deeply($s->{free}, [{gpu=>7,cpu=>112,mem=>131072}], 'model, CPU, partition, drain, memory');
is($s->{gpu_room}, 2, 'typed quota counted in correct pool');
is(choose($c, $s)->{gpus}, 2, 'first eligible size');
is(choose(pick('fixed'), $s)->{gpus}, 6, 'fixed job never shrinks');
is(choose($c, undef)->{decision}, 'QUEUE_PREFERRED', 'no implicit alternative');
my $global = $qos;
$global =~ s/20\(14\)/20(19)/;
is(capacity($c, $nodes, $global, 100)->{gpu_room}, 1, 'global GRES pool may bind');
my $unknown = capacity($c, $nodes, "QOS=normal(1)\n GrpTRES=gres/gpu:a6000=N(3)", 101);
ok(!defined($unknown->{gpu_room}), 'unbounded or unavailable is not a numeric estimate');
is(evaluate($c,$unknown)->[0]{state}, 'UNKNOWN_QUOTA', 'unknown never treated as a fit');
is(choose($c,$unknown)->{gpus}, 6, 'queues the preferred size if quota unknown');
$s->{gpu_room}=0;
is(choose($c,$s)->{decision}, 'QUEUE_PREFERRED', 'no fit queues preference once');
$s->{gpu_room}=8;
$s->{free}=[{gpu=>4,cpu=>128,mem=>131072},{gpu=>2,cpu=>128,mem=>131072}];
is(choose($c,$s)->{gpus}, 4, 'no pooling across nodes');
$s->{free}[0]{cpu}=47;
is(choose($c,$s)->{gpus}, 2, 'CPU can bind');
$s->{free}[1]{mem}=1024;
$s->{free}[0]{mem}=1024;
is(evaluate($c,$s)->[3]{state}, 'NODE', 'insufficient per-node memory');
my $sweep = pick('array');
my $plan = choose($sweep, undef);
is($plan->{peak_gpus},3,'array concurrency cap');
like(join(' ', options($sweep,$plan,'/tmp/test')), qr/--array=0-23%3/, 'array request');
my $pre = pick('restartable');
like(join(' ', options($pre,choose($pre,undef),'/tmp/test')), qr/--requeue\b/, 'requeue opt-in');
for my $pair ([run_id=>'../bad'], [parallel=>2], [minutes=>0], [gpu_options=>[2,2]],
              [gpu_options=>[]], [args=>[{}]], [gpu_type=>'a:3'], [task=>'relative.sh'],
              [preemptible=>JSON::PP::true], [typo=>'ok']) {
    my ($key,$value)=@$pair;
    eval { validate({%$c, $key=>$value}) };
    ok($@, "reject $key");
}
eval { evaluate($c, {%$s,scope=>'different'}) };
like($@, qr/mismatch/, 'scope must match profile');
eval { capacity($c, 'NodeName=unknown', $qos, 100) };
like($@, qr/inventory/, 'reject missing inventory');
my $malformed = $nodes;
$malformed =~ s/GresUsed/Other/g;
eval { capacity($c, $malformed, $qos, 100) };
like($@, qr/GresUsed/, 'missing node usage does not count as free');
is(replay($c,'examples/history.jsonl')->{per_shape}{2}{FIT},2,'replay per-size count');
done_testing;
