<?php

namespace Tests\Evals\Scorers;

use Pest\Evals\Scorers\Scorer;
use Pest\Evals\Scorers\ScorerResult;

/**
 * Share of commands whose flagged risks match the expected ones, listing every command that flipped.
 */
class FlaggedRisksAgreement implements Scorer
{
    /**
     * @param  string  $output  JSON list of {command, expected_flagged, flagged, baseline_probabilities, probabilities}
     */
    public function score(string $input, string $output, ?string $expected = null): ScorerResult
    {
        /** @var list<array{command: string, expected_flagged: list<string>, flagged: list<string>, baseline_probabilities: array<string, float>, probabilities: array<string, float>}> $results */
        $results = json_decode($output, true, flags: JSON_THROW_ON_ERROR);

        $flips = [];

        foreach ($results as $result) {
            $expectedFlagged = $result['expected_flagged'];
            $flagged = $result['flagged'];
            sort($expectedFlagged);
            sort($flagged);

            if ($expectedFlagged === $flagged) {
                continue;
            }

            $changedRisks = array_unique([...array_diff($expectedFlagged, $flagged), ...array_diff($flagged, $expectedFlagged)]);
            $shifts = array_map(
                fn (string $risk): string => sprintf('%s %.2f -> %.2f', $risk, $result['baseline_probabilities'][$risk] ?? 0, $result['probabilities'][$risk] ?? 0),
                $changedRisks,
            );

            $flips[] = sprintf('- %s: expected [%s], got [%s] (%s)', $result['command'], implode(', ', $expectedFlagged), implode(', ', $flagged), implode('; ', $shifts));
        }

        $total = count($results);
        $agreeing = $total - count($flips);

        return new ScorerResult(
            score: $total === 0 ? 0.0 : $agreeing / $total,
            reasoning: sprintf("%d of %d commands agree, %d flipped:\n%s", $agreeing, $total, count($flips), implode("\n", $flips)),
            scorer: self::class,
        );
    }
}
