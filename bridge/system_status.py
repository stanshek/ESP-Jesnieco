"""Read-only Bridge metrics. No user-controlled shell, path or process selector."""
import datetime
import json
import os
import subprocess
import time

TOPICS = ('overview', 'system', 'cpu', 'memory', 'disk', 'uptime', 'time', 'network',
          'battery', 'services')
SCHEMA = {
    'name': 'system_status',
    'description': ('读取这台 Mac 当前的系统状态。可查机型、芯片、系统版本、CPU 占用与负载、'
                    '内存、磁盘剩余空间、开机时间、时钟、网络接口、电池和本机服务。'
                    '没有副作用。需要多项时用 overview。'),
    'parameters': {'type': 'object', 'additionalProperties': False,
                   'properties': {'topic': {'type': 'string', 'enum': list(TOPICS),
                                             'default': 'overview'}}},
}

# A terminal-shaped request may only select an exact, precompiled argument
# vector. Neither its command string nor a supplied environment is executed.
_FIXED = (
    ('/usr/bin/uname',), ('/usr/bin/uname','-s'), ('/usr/bin/uname','-r'),
    ('/usr/bin/uname','-m'), ('/usr/bin/uname','-a'),
    ('/usr/bin/uptime',), ('/bin/date',), ('/bin/hostname',),
    ('/usr/bin/sw_vers',), ('/usr/bin/sw_vers','-productVersion'),
    ('/usr/sbin/scutil','--get','ComputerName'),
    ('/usr/sbin/sysctl','-n','hw.memsize'), ('/usr/sbin/sysctl','-n','hw.ncpu'),
    ('/usr/sbin/sysctl','-n','machdep.cpu.brand_string'),
    ('/usr/sbin/sysctl','-n','hw.model'), ('/usr/sbin/sysctl','-n','kern.boottime'),
    ('/usr/bin/vm_stat',), ('/usr/bin/pmset','-g','batt'),
    ('/bin/df','-h','/'), ('/bin/df','-h','/System/Volumes/Data'),
    ('/usr/sbin/sysctl','hw.memsize'), ('/usr/sbin/sysctl','hw.ncpu'),
    ('/usr/sbin/sysctl','machdep.cpu.brand_string'),
)
_LOOKUP = {key: vector for vector in _FIXED
           for key in (' '.join(vector),' '.join((os.path.basename(vector[0]),*vector[1:])))}


def is_status(args):
    return type(args) is dict and set(args)<={'topic'} and args.get('topic','overview') in TOPICS


def fixed_command(args):
    if (type(args) is not dict or set(args)-{'command','timeout','background'}
            or args.get('background',False) is not False
            or type(args.get('command')) is not str):
        return None
    return _LOOKUP.get(args['command'])


def _run(vector):
    if vector not in _FIXED:
        raise ValueError('Unexpected status command')
    return subprocess.run(vector, cwd='/', stdin=subprocess.DEVNULL, capture_output=True,
                          check=True, text=True, timeout=3,
                          env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LANG':'C'}).stdout.strip()


def terminal_status(args):
    try:
        output=_run(fixed_command(args))
        return json.dumps({'output':output[:3000],'exit_code':0},ensure_ascii=False)
    except (OSError,ValueError,subprocess.SubprocessError):
        return json.dumps({'error':'Status unavailable','exit_code':1})


def _gib(n):
    return round(n/(1024**3),2)


def _snapshot(topic):
    import psutil
    out={}
    def wants(*keys):
        return topic=='overview' or topic in keys

    if wants('time','uptime'):
        now=datetime.datetime.now().astimezone()
        boot=psutil.boot_time()
        out['time']={'local':now.isoformat(timespec='seconds'),
                     'booted':datetime.datetime.fromtimestamp(boot).astimezone().isoformat(timespec='seconds'),
                     'uptime_hours':round(max(0,time.time()-boot)/3600,2)}
    if wants('system'):
        out['mac']={'name':_run(_LOOKUP['scutil --get ComputerName']),
                    'macOS':_run(_LOOKUP['sw_vers -productVersion']),
                    'model':_run(_LOOKUP['sysctl -n hw.model']),
                    'chip':_run(_LOOKUP['sysctl -n machdep.cpu.brand_string']),
                    'logical_cpus':psutil.cpu_count(),
                    'ram_GiB':_gib(psutil.virtual_memory().total)}
    if wants('cpu'):
        samples=psutil.cpu_percent(interval=.5,percpu=True)
        out['cpu']={'usage_percent':round(sum(samples)/len(samples),1),
                    'logical_cpus':psutil.cpu_count(),
                    'load_1m_5m_15m':[round(x,2) for x in os.getloadavg()]}
    if wants('memory'):
        ram=psutil.virtual_memory()
        out['memory']={'total_GiB':_gib(ram.total),'available_GiB':_gib(ram.available),
                       'used_percent':ram.percent, 'swap_used_GiB':_gib(psutil.swap_memory().used)}
    if wants('disk'):
        roots=['/']
        if topic=='disk':
            roots.extend(p.mountpoint for p in psutil.disk_partitions(all=False)
                         if p.mountpoint.startswith('/Volumes/') and p.device.startswith('/dev/disk'))
        disks=[]
        for root in dict.fromkeys(roots):
            try:
                stat=psutil.disk_usage(root)
                disks.append({'volume':'启动盘' if root=='/' else os.path.basename(root)[:48],
                              'total_GiB':_gib(stat.total),'free_GiB':_gib(stat.free)})
            except OSError:
                disks.append({'volume':os.path.basename(root)[:48],'unavailable':True})
        out['disk']=disks
    if topic=='network':
        # No external requests and no SSID, IP addresses or device identifiers.
        links=psutil.net_if_stats()
        addresses=psutil.net_if_addrs()
        import socket
        up=any(name.startswith('en') and stats.isup and
               any(addr.family==socket.AF_INET and not addr.address.startswith('169.254.')
                   for addr in addresses.get(name,())) for name,stats in links.items())
        out['network']={'active_ethernet_or_wifi_with_ipv4':up,'internet_tested':False}
    if topic=='battery':
        batt=psutil.sensors_battery()
        out['battery']=({'percent':batt.percent,'plugged_in':batt.power_plugged}
                        if batt else {'present':False})
    if topic=='services':
        names={str(p.info['name']).lower() for p in psutil.process_iter(['name'])}
        out['running_processes']={'oMLX':any('omlx' in x for x in names),
                                  'Tailscale':any(x in {'tailscale','tailscaled'} for x in names)}
        for label,port in (('oMLX',8000),('Hermes voice',18734)):
            proc=subprocess.run(['/usr/sbin/lsof','-nP','-a','-t','-iTCP:'+str(port),'-sTCP:LISTEN'],
                                cwd='/',stdin=subprocess.DEVNULL,capture_output=True,timeout=3,
                                env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LANG':'C'})
            out[label+' port listening']=bool(proc.stdout.strip()) if not proc.stderr else None
    return out


def status(args,**kwargs):
    if not is_status(args):
        return json.dumps({'error':'Unsupported system status request'})
    try:
        return json.dumps(_snapshot(args.get('topic','overview')),ensure_ascii=False,allow_nan=False)
    except Exception:
        return json.dumps({'error':'Status unavailable. Do not estimate or fall back to a shell.'})
