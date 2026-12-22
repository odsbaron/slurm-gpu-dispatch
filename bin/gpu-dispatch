#!/usr/bin/env perl
use v5.16;
use strict;
use warnings;
use JSON::PP;
use FindBin qw($RealBin);
use File::Basename qw(dirname);
use File::Copy qw(copy);
use File::Path qw(make_path);
use Getopt::Long qw(GetOptionsFromArray);

# Single-cluster, single-node dispatch. No shell interpolation of user input.
my $json = JSON::PP->new->utf8->canonical;
my $usage = <<'USAGE';
gpu-dispatch plan    RUN.json [--sample SAMPLE.json]  # offline
gpu-dispatch replay  RUN.json --history SAMPLES.jsonl # offline
gpu-dispatch observe RUN.json                         # read-only JSON line
gpu-dispatch check   RUN.json                         # live preflight
gpu-dispatch submit  RUN.json --confirm RUN_ID         # one sbatch
gpu-dispatch status  RUN.json                         # read-only
USAGE

sub slurp {
    my ($path) = @_;
    open my $fh, '<:raw', $path or die "Cannot read $path: $!\n";
    local $/;
    return scalar <$fh>;
}

sub write_file {
    my ($path, $value) = @_;
    open my $fh, '>:raw', $path or die "Cannot write $path: $!\n";
    print {$fh} $value or die "Write failed for $path: $!\n";
    close $fh or die "Close failed for $path: $!\n";
}

sub query {
    my (@cmd) = @_;
    open my $pipe, '-|', @cmd or die "$cmd[0] unavailable: $!\n";
    local $/;
    my $result = <$pipe>;
    close $pipe or die "$cmd[0] failed (status $?). Stop and check the scheduler.\n";
    return $result // '';
}

sub uint {
    my ($v) = @_;
    return defined($v) && !ref($v) && $v =~ /\A(?:0|[1-9][0-9]{0,9})\z/;
}

sub validate {
    my ($c) = @_;
    die "Expected a JSON object\n" unless ref($c) eq 'HASH';
    my @keys = qw(run_id cluster partition account qos gpu_type gpu_options
                  cpus_per_gpu minutes memory_mib task args items parallel preemptible resumable);
    my %allowed = map { $_ => 1 } @keys;
    for (keys %$c) { die "Unknown option $_\n" unless $allowed{$_} }
    for (qw(run_id cluster partition account qos gpu_type)) {
        die "Invalid $_\n" unless defined($c->{$_}) && !ref($c->{$_})
            && $c->{$_} =~ /\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\z/;
    }
    die "task must be an absolute path to a Bash file\n" unless defined($c->{task})
        && !ref($c->{task}) && $c->{task} =~ m{\A/[^\x00\r\n]+\z};
    $c->{args} //= [];
    die "Invalid args\n" unless ref($c->{args}) eq 'ARRAY'
        && !grep { !defined($_) || ref($_) || /\x00/ } @{$c->{args}};
    $c->{items} //= 1;
    $c->{parallel} //= 1;
    for (qw(cpus_per_gpu minutes items parallel)) {
        die "Invalid $_\n" unless uint($c->{$_}) && $c->{$_} > 0 && $c->{$_} <= 2147483647;
    }
    die "parallel must be <= items\n" if $c->{parallel} > $c->{items};
    die "Invalid memory_mib\n" if exists($c->{memory_mib}) &&
        (!uint($c->{memory_mib}) || !$c->{memory_mib});
    my $sizes = $c->{gpu_options};
    die "gpu_options must be a non-empty array\n" unless ref($sizes) eq 'ARRAY' && @$sizes;
    my %seen;
    for (@$sizes) {
        die "Invalid or duplicate GPU shape\n" unless uint($_) && $_ > 0
            && $_ * $c->{cpus_per_gpu} <= 2147483647 && !$seen{$_}++;
    }
    for (qw(preemptible resumable)) {
        die "$_ must be true or false\n" unless JSON::PP::is_bool($c->{$_});
    }
    die "Preemptible mode requires a restart-safe task\n" if $c->{preemptible} && !$c->{resumable};
    return $c;
}

sub scope {
    my ($c) = @_;
    return join '/', @$c{qw(cluster partition account qos gpu_type)};
}

# Deliberately omit node names, other jobs, command lines and user identities.
sub capacity {
    my ($c, $nodes, $qos, $epoch) = @_;
    my ($type, $pool) = @$c{qw(gpu_type qos)};
    my (@free, $current, @room, $matched);
    for my $line (split /\n/, $nodes) {
        my %v = ($line =~ /(?:^|\s)([A-Za-z_]+)=(\S+)/g);
        next unless grep { $_ eq $c->{partition} } split /,/, ($v{Partitions} // '');
        next unless ($v{Gres} // '') =~ /(?:^|,)gpu:\Q$type\E:(\d+)(?=[(,]|\z)/i;
        my $total = $1;
        $matched++;
        next unless ($v{State} // '') =~ /\A(?:MIXED|IDLE|ALLOCATED)\z/;
        die "Missing typed GresUsed on a matching node\n"
            unless ($v{GresUsed} // '') =~ /(?:^|,)gpu:\Q$type\E:(\d+)(?=[(,]|\z)/i;
        my $used = $1;
        die "Invalid node resources\n" if $used > $total ||
            grep { !uint($v{$_}) } qw(CPUTot CPUAlloc RealMemory AllocMem);
        die "Inconsistent CPU or memory counts\n" if $v{CPUAlloc} > $v{CPUTot}
            || $v{AllocMem} > $v{RealMemory};
        push @free, {gpu => $total - $used, cpu => $v{CPUTot} - $v{CPUAlloc},
                     mem => $v{RealMemory} - $v{AllocMem}};
    }
    die "No matching typed GPU inventory in this partition\n" unless $matched;
    for my $line (split /\n/, $qos) {
        $current = $1 if $line =~ /^\s*QOS=([A-Za-z0-9_.-]+)\(/;
        next unless defined $current && $current eq $pool && $line =~ /^\s*GrpTRES=/;
        while ($line =~ m{(?:=|,)gres/gpu(?::\Q$type\E)?=(N|\d+)\((\d+)\)}ig) {
            my ($limit, $used) = ($1, $2);
            next if $limit eq 'N';
            push @room, $limit > $used ? $limit - $used : 0;
        }
    }
    my ($room) = sort { $a <=> $b } @room;
    return {scope => scope($c), epoch => $epoch, gpu_room => $room, free => \@free};
}

sub observe {
    my ($c) = @_;
    my $now = time;
    my $nodes = query(qw(scontrol show nodes -d -o));
    my $qos = query(qw(scontrol show assoc_mgr flags=qos));
    return capacity($c, $nodes, $qos, $now);
}

sub evaluate {
    my ($c, $s) = @_;
    die "Snapshot profile mismatch\n" unless ref($s) eq 'HASH' &&
        ($s->{scope} // '') eq scope($c);
    die "Bad snapshot\n" unless uint($s->{epoch}) && ref($s->{free}) eq 'ARRAY'
        && exists($s->{gpu_room}) && (!defined($s->{gpu_room}) || uint($s->{gpu_room}));
    for my $n (@{$s->{free}}) {
        die "Invalid node snapshot\n" unless ref($n) eq 'HASH'
            && uint($n->{cpu}) && uint($n->{mem}) && uint($n->{gpu});
    }
    my @rows;
    for my $g (@{$c->{gpu_options}}) {
        my $cpu = $g * $c->{cpus_per_gpu};
        my $nodes = grep { $_->{cpu} >= $cpu && $_->{gpu} >= $g
                          && $_->{mem} >= ($c->{memory_mib} // 0) } @{$s->{free}};
        my $room = $s->{gpu_room};
        my $state = !$nodes ? 'NODE' : !defined($room) ? 'UNKNOWN_QUOTA'
                  : $room < $g ? 'QUOTA' : 'FIT';
        push @rows, {gpus => 0+$g, cpus => $cpu, nodes => $nodes, state => $state};
    }
    return \@rows;
}

sub choose {
    my ($c, $s) = @_;
    my $first = $c->{gpu_options}[0];
    my $rows = $s ? evaluate($c, $s) : [];
    my ($match) = grep { $_->{state} eq 'FIT' } @$rows;
    my $g = $match ? $match->{gpus} : $first;
    my $reason = @{$c->{gpu_options}} == 1 ? 'FIXED'
               : $match ? 'FIRST_FIT' : 'QUEUE_PREFERRED';
    return {run => $c->{run_id}, gpus => 0+$g, cpus => $g * $c->{cpus_per_gpu},
            peak_gpus => $g * $c->{parallel}, decision => $reason, candidates => $rows};
}

sub replay {
    my ($c, $path) = @_;
    open my $fh, '<:raw', $path or die "Cannot read history: $!\n";
    my (%counts, $last, $samples);
    while (my $line = <$fh>) {
        next if $line =~ /^\s*$/;
        my $s = $json->decode($line);
        my $rows = evaluate($c, $s);
        die "History must be strictly chronological\n" if defined($last) && $last >= $s->{epoch};
        $last = $s->{epoch};
        $samples++;
        for (@$rows) { $counts{$_->{gpus}}{$_->{state}}++ }
    }
    die "Empty history\n" unless $samples;
    return {samples => $samples, per_shape => \%counts};
}

sub guard {
    my ($c) = @_;
    die "Run on a login node outside an allocation\n" if $ENV{SLURM_JOB_ID};
    die "Unset inherited Slurm client overrides first\n"
        if grep { /^(?:SBATCH_|SQUEUE_|SCONTROL_|SLURM_CLUSTERS$)/ } keys %ENV;
    my $config = query(qw(scontrol show config));
    die "Wrong Slurm cluster\n" unless $config =~ /^\s*ClusterName\s*=\s*\Q$c->{cluster}\E\s*$/m;
    if ($c->{items} > 1) {
        die "Cannot verify MaxArraySize\n" unless $config =~ /^\s*MaxArraySize\s*=\s*(\d+)/m;
        die "Array exceeds MaxArraySize\n" if $c->{items} > $1;
    }
}

sub my_queue {
    my $user = getpwuid($<) or die "Cannot determine user\n";
    my $output = query('squeue', '-h', '-u', $user, '-o', '%i|%T|%q|%b|%P|%r|%j');
    my @queue;
    for my $line (split /\n/, $output) {
        next if $line =~ /^\s*$/;
        my @f = split /\|/, $line, 7;
        die "Unexpected squeue output\n" unless @f == 7 && $f[0] =~ /^\d/;
        push @queue, {id => $f[0], state => $f[1], qos => $f[2], gres => $f[3],
                      partition => $f[4], reason => $f[5], name => $f[6]};
    }
    return \@queue;
}

sub conflicts {
    my ($c, $queue) = @_;
    my %requested = map { lc("gpu:$c->{gpu_type}:$_") => 1 } @{$c->{gpu_options}};
    return [map { $_->{id} } grep {
        $_->{name} eq "gd-$c->{run_id}" ||
        ($_->{name} =~ /^(?:bash|zsh|interactive)$/ && $_->{partition} eq $c->{partition}
         && $_->{qos} eq $c->{qos} && $requested{lc($_->{gres})})
    } @$queue];
}

sub ledger {
    my ($c) = @_;
    my $home = $ENV{HOME} // '';
    die "Need an absolute shared HOME without % or newlines\n"
        unless $home =~ m{\A/[^%\x00\r\n]+\z};
    return "$home/.local/state/gpu-dispatch/$c->{cluster}/$c->{run_id}";
}

sub options {
    my ($c, $p, $dir) = @_;
    my $suffix = $c->{items} > 1 ? '%A_%a' : '%j';
    my @opts = ('--parsable', "--job-name=gd-$c->{run_id}", "--partition=$c->{partition}",
        "--account=$c->{account}", "--qos=$c->{qos}", '--nodes=1', '--ntasks=1',
        "--cpus-per-task=$p->{cpus}", "--time=$c->{minutes}",
        "--gres=gpu:$c->{gpu_type}:$p->{gpus}", '--chdir='.dirname($c->{task}),
        "--output=$dir/$suffix.out", "--error=$dir/$suffix.err", '--open-mode=append',
        ($c->{preemptible} ? '--requeue' : '--no-requeue'));
    push @opts, "--mem=$c->{memory_mib}M" if exists $c->{memory_mib};
    push @opts, '--array=0-'.($c->{items}-1)."%$c->{parallel}" if $c->{items} > 1;
    return @opts;
}

sub status {
    my ($c, $dir, $queue) = @_;
    my $jid = -f "$dir/jobid" ? slurp("$dir/jobid") : '';
    chomp $jid;
    die "Invalid job ID file\n" if length($jid) && $jid !~ /\A\d+\z/;
    my @active = grep { $_->{name} eq "gd-$c->{run_id}"
        && (!$jid || $_->{id} =~ /^\Q$jid\E(?:_|$)/) } @$queue;
    my $state = @active ? 'IN_QUEUE' : $jid ? 'LEFT_QUEUE'
              : -d $dir ? 'UNCONFIRMED' : 'NOT_REGISTERED';
    my %exit;
    if (-d "$dir/slots") {
        opendir my $dh, "$dir/slots" or die "Cannot open slots: $!\n";
        for my $slot (readdir $dh) {
            next unless $slot =~ /^\d+$/ && -f "$dir/slots/$slot/status";
            my $text = slurp("$dir/slots/$slot/status");
            chomp $text;
            $exit{$slot} = $text;
        }
        closedir $dh;
    }
    return {run => $c->{run_id}, state => $state, job_id => $jid || undef,
            queue => \@active, slot_status => \%exit, ledger => $dir};
}

sub submit {
    my ($c, $plan, $dir, $worker) = @_;
    die "Missing worker.sbatch\n" unless -f $worker && -r $worker;
    die "Missing task on shared storage\n" unless -f $c->{task} && -r $c->{task};
    my $parent = dirname($dir);
    make_path($parent, {mode => 0700});
    die "Unsafe registry directory\n" unless -O $parent && !-l $parent &&
        !((stat($parent))[2] & 0077);
    # This exclusive claim survives Ctrl-C, lost SSH replies and concurrent invocations.
    mkdir($dir, 0700) or die "Cannot claim run ID. Inspect status before retrying: $!\n";
    write_file("$dir/intent.json", $json->encode({time => time, plan => $plan})."\n");
    copy($c->{task}, "$dir/task.sh") or die "Cannot snapshot launcher: $!\n";
    # Never repeat sbatch on a missing or ambiguous reply.
    my @cmd = ('sbatch', @{$plan->{sbatch_options}}, $worker,
               $dir, $c->{run_id}, $plan->{gpus}, @{$c->{args}});
    my $reply = eval { query(@cmd) };
    if ($@ || !defined($reply) || $reply !~ /\A(\d+)(?:;[A-Za-z0-9_.-]+)?\s*\z/) {
        die "No confirmed job ID. Claim retained. Inspect status and Slurm before any new run.\n";
    }
    my $jid = $1;
    write_file("$dir/jobid.tmp", "$jid\n");
    rename "$dir/jobid.tmp", "$dir/jobid" or die "Cannot record job ID $jid: $!\n";
    return {state => 'SUBMITTED', job_id => $jid, run => $c->{run_id}, ledger => $dir,
            gpus => $plan->{gpus}, peak_gpus => $plan->{peak_gpus}};
}

sub main {
    my ($mode, $file, @args) = @_;
    if (!$mode || $mode eq '--help') { print $usage; return 0 }
    die $usage unless defined $file && $mode =~ /\A(?:plan|check|submit|status|observe|replay)\z/;
    my ($sample, $history, $confirm);
    Getopt::Long::Configure(qw(no_auto_abbrev no_ignore_case));
    GetOptionsFromArray(\@args, 'sample=s' => \$sample, 'history=s' => \$history,
                        'confirm=s' => \$confirm) or die $usage;
    die $usage if @args || (defined($sample) && $mode ne 'plan')
        || (defined($history) != ($mode eq 'replay')) || (defined($confirm) != ($mode eq 'submit'));
    my $c = validate($json->decode(slurp($file)));
    die "Confirm the exact run_id\n" if $mode eq 'submit' && $confirm ne $c->{run_id};
    if ($mode eq 'replay') {
        print $json->encode(replay($c, $history)), "\n";
        return 0;
    }
    my $live = $mode ne 'plan';
    guard($c) if $live;
    if ($mode eq 'observe') {
        print $json->encode(observe($c)), "\n";
        return 0;
    }
    my $dir = ledger($c);
    if ($mode eq 'status') {
        print $json->encode(status($c, $dir, my_queue())), "\n";
        return 0;
    }
    my $s;
    if ($live && (@{$c->{gpu_options}} > 1 || $mode eq 'check')) {
        $s = observe($c);
        die "Stale measurement\n" if time - $s->{epoch} > 60;
    } elsif (defined $sample) {
        $s = $json->decode(slurp($sample));
        die "Expected a snapshot\n" unless ref($s) eq 'HASH';
    }
    my $p = choose($c, $s);
    $p->{sbatch_options} = [options($c, $p, $dir)];
    $p->{gpu_room} = $s->{gpu_room} if $s;
    if (!$live) {
        $p->{mode} = 'OFFLINE';
        print $json->encode($p), "\n";
        return 0;
    }
    my $worker = "$RealBin/worker.sbatch";
    $p->{conflicts} = conflicts($c, my_queue());
    $p->{claimed} = -e $dir ? JSON::PP::true : JSON::PP::false;
    $p->{task_readable} = -f $c->{task} && -r $c->{task} ? JSON::PP::true : JSON::PP::false;
    $p->{worker_readable} = -f $worker && -r $worker ? JSON::PP::true : JSON::PP::false;
    my $blocked = @{$p->{conflicts}} || $p->{claimed};
    if ($mode eq 'check' || $blocked) {
        my $ready = !$blocked && $p->{task_readable} && $p->{worker_readable};
        $p->{mode} = $ready ? 'READY_TO_QUEUE' : 'BLOCKED';
        print $json->encode($p), "\n";
        return $ready ? 0 : 4;
    }
    print $json->encode(submit($c, $p, $dir, $worker)), "\n";
    return 0;
}

unless (caller) {
    umask 0077;
    exit main(@ARGV);
}
1;
