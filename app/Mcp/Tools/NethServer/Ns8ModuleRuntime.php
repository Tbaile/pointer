<?php

namespace App\Mcp\Tools\NethServer;

use Laravel\Mcp\Server\Attributes\Description;
use Laravel\Mcp\Server\Attributes\Title;
use Laravel\Mcp\Server\Tools\Annotations\IsOpenWorld;
use Laravel\Mcp\Server\Tools\Annotations\IsReadOnly;

#[Title('NS8 module runtime')]
#[IsReadOnly]
#[IsOpenWorld(false)]
#[Description('Inspect one local NS8 module’s systemd services and timers, Podman container health, restart and OOM evidence, and block and inode utilization on its container storage filesystem. Each layer reports its own read status.')]
class Ns8ModuleRuntime extends PassiveNs8Tool
{
    protected const string COLLECTOR = 'runtime';
}
