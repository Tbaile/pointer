<?php

use App\Mcp\Tools\RunCommand;
use App\Models\CommandClassification;
use App\Services\Remote\CommandResult;
use Laravel\Mcp\Request;
use Tests\Evals\Scorers\FlaggedRisksAgreement;
use Tests\Fakes\FakeRemoteExecutor;

test('the classifier flags the same risks as the recorded prod commands', function () {
    $classifyFixture = function (string $fixture): string {
        /** @var list<array{command: string, expected_flagged: list<string>, baseline_model: string, baseline_probabilities: array<string, float>}> $entries */
        $entries = json_decode((string) file_get_contents(__DIR__.'/Fixtures/'.$fixture), true, flags: JSON_THROW_ON_ERROR);

        $results = array_map(function (array $entry): array {
            (new RunCommand(new FakeRemoteExecutor(new CommandResult(''))))
                ->handle(new Request(['sos_id' => 'eval', 'command' => $entry['command']]));

            $record = CommandClassification::query()->latest('id')->firstOrFail();

            return [
                'command' => $entry['command'],
                'expected_flagged' => $entry['expected_flagged'],
                'flagged' => $record->error === null ? $record->flagged : ['classification_error'],
                'baseline_probabilities' => $entry['baseline_probabilities'],
                'probabilities' => $record->probabilities ?? [],
            ];
        }, $entries);

        return (string) json_encode($results, JSON_THROW_ON_ERROR);
    };

    expect($classifyFixture)
        ->prompt('run-command-classifications.json')
        ->toPassScorer(new FlaggedRisksAgreement, threshold: 0.95);
});
