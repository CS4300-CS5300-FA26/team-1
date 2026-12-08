Feature: Exercise catalog, generated templates and swaps (ADR-023)
  As a lifter, I want workouts built from a large exercise library,
  so that my training has variety and I can change anything I don't like.

  Scenario: See how to do an exercise
    Given I am a lifter browsing the exercise library
    When I search the library for "goblet" and open Dumbbell Goblet Squat
    Then I see its main muscle and numbered how-to steps

  Scenario: Generate a template from muscles and equipment
    Given I am a lifter browsing the exercise library
    When I generate a 4-exercise template for my chest and back with dumbbells
    Then I have a new template with 4 dumbbell exercises for chest and back

  Scenario: Swap an exercise in a template
    Given I am a lifter with my own template holding Barbell Bench Press
    When I replace Barbell Bench Press with Dumbbell Bench Press in my template
    Then the template holds Dumbbell Bench Press with the same sets and reps

  Scenario: Swap an exercise before starting it
    Given I am a lifter with a workout in progress holding Barbell Bench Press
    When I swap that exercise for Push-Up
    Then the workout holds Push-Up instead, with fresh sets to tick off

  Scenario: The weekly plan keeps exercises for a block, then changes them
    Given I am a lifter with dumbbells and a barbell
    When the plan generator builds the last week of one block and the first of the next
    Then the second week uses different exercises from the catalog

  Scenario: Level up still works within a block
    Given I am a lifter with dumbbells and a barbell
    When the plan generator builds two weeks in the same block
    Then both weeks prescribe the same exercises
