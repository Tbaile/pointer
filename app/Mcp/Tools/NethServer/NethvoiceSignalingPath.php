<?php

namespace App\Mcp\Tools\NethServer;

use Laravel\Mcp\Server\Attributes\Description;
use Laravel\Mcp\Server\Attributes\Title;
use Laravel\Mcp\Server\Tools\Annotations\IsOpenWorld;
use Laravel\Mcp\Server\Tools\Annotations\IsReadOnly;

#[Title('NethVoice Signaling Path')]
#[Description('Compare allocated SIP ports and Asterisk listeners with the node-local proxy route and live Kamailio destination for one NethVoice module. Each layer reports its own evidence.')]
#[IsReadOnly]
#[IsOpenWorld(false)]
class NethvoiceSignalingPath extends PassiveNs8Tool
{
    protected const string COLLECTOR = 'signaling';
}
