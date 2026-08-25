<?php

namespace PHPNomad\GraphQL\Webonyx\Tests\Unit;

use GraphQL\Error\ClientAware;
use GraphQL\Error\CoercionError;
use GraphQL\Error\Error;
use GraphQL\Error\ProvidesExtensions;
use Mockery;
use PHPUnit\Framework\TestCase;
use PHPNomad\Di\Interfaces\InstanceProvider;
use PHPNomad\GraphQL\Interfaces\FieldResolver;
use PHPNomad\GraphQL\Interfaces\ResolverContext;
use PHPNomad\GraphQL\Interfaces\TypeDefinition;
use PHPNomad\GraphQL\Webonyx\Strategies\WebonyxGraphQLStrategy;
use PHPNomad\Http\Interfaces\Request;

class WebonyxGraphQLStrategyTest extends TestCase
{
    protected function tearDown(): void
    {
        Mockery::close();
    }

    public function testExecuteReturnsDataFromResolver(): void
    {
        $resolver = new class implements FieldResolver {
            public function resolve(mixed $rootValue, array $args, ResolverContext $context): mixed
            {
                return [
                    ['id' => '1', 'title' => 'The Pragmatic Programmer'],
                    ['id' => '2', 'title' => 'Clean Code'],
                ];
            }
        };

        $resolverClass = get_class($resolver);

        $typeDefinition = new class($resolverClass) implements TypeDefinition {
            public function __construct(private string $resolverClass)
            {
            }

            public function getSdl(): string
            {
                return "type Book { id: ID! title: String! }\nextend type Query { books: [Book!]! }";
            }

            public function getResolvers(): array
            {
                return [
                    'Query' => [
                        'books' => $this->resolverClass,
                    ],
                ];
            }
        };

        $container = Mockery::mock(InstanceProvider::class);
        $container->shouldReceive('get')->with($resolverClass)->andReturn($resolver);

        $context = Mockery::mock(ResolverContext::class);

        $strategy = new WebonyxGraphQLStrategy($container);
        $strategy->registerTypeDefinition(fn() => $typeDefinition);

        $result = $strategy->execute('{ books { id title } }', [], $context);

        $this->assertArrayHasKey('data', $result);
        $this->assertCount(2, $result['data']['books']);
        $this->assertSame('1', $result['data']['books'][0]['id']);
        $this->assertSame('The Pragmatic Programmer', $result['data']['books'][0]['title']);
        $this->assertSame('2', $result['data']['books'][1]['id']);
        $this->assertSame('Clean Code', $result['data']['books'][1]['title']);
    }

    public function testSchemaIsRebuildAfterNewDefinitionRegistered(): void
    {
        $container = Mockery::mock(InstanceProvider::class);
        $context = Mockery::mock(ResolverContext::class);

        $resolver = new class implements FieldResolver {
            public function resolve(mixed $rootValue, array $args, ResolverContext $context): mixed
            {
                return 'hello';
            }
        };

        $resolverClass = get_class($resolver);
        $container->shouldReceive('get')->with($resolverClass)->andReturn($resolver);

        $typeDefinition = new class($resolverClass) implements TypeDefinition {
            public function __construct(private string $resolverClass)
            {
            }

            public function getSdl(): string
            {
                return "extend type Query { greeting: String }";
            }

            public function getResolvers(): array
            {
                return [
                    'Query' => ['greeting' => $this->resolverClass],
                ];
            }
        };

        $strategy = new WebonyxGraphQLStrategy($container);

        // First execute — no types registered yet, just Query/Mutation base
        $result = $strategy->execute('{ __typename }', [], $context);
        $this->assertArrayHasKey('data', $result);

        // Register definition — schema should be invalidated
        $strategy->registerTypeDefinition(fn() => $typeDefinition);

        $result = $strategy->execute('{ greeting }', [], $context);
        $this->assertArrayHasKey('data', $result);
        $this->assertSame('hello', $result['data']['greeting']);
    }

    public function testDefaultPropertyResolutionUsedWhenNoResolverRegistered(): void
    {
        $container = Mockery::mock(InstanceProvider::class);
        $context = Mockery::mock(ResolverContext::class);

        $typeDefinition = new class implements TypeDefinition {
            public function getSdl(): string
            {
                return "type Author { name: String }\nextend type Query { author: Author }";
            }

            public function getResolvers(): array
            {
                $authorResolver = new class implements FieldResolver {
                    public function resolve(mixed $rootValue, array $args, ResolverContext $context): mixed
                    {
                        return ['name' => 'Alex'];
                    }
                };

                return [
                    'Query' => ['author' => get_class($authorResolver)],
                ];
            }
        };

        $resolvers = $typeDefinition->getResolvers();
        $authorResolverClass = $resolvers['Query']['author'];
        $authorResolver = new $authorResolverClass();

        $container->shouldReceive('get')->with($authorResolverClass)->andReturn($authorResolver);

        $strategy = new WebonyxGraphQLStrategy($container);
        $strategy->registerTypeDefinition(fn() => $typeDefinition);

        $result = $strategy->execute('{ author { name } }', [], $context);

        $this->assertArrayHasKey('data', $result);
        $this->assertSame('Alex', $result['data']['author']['name']);
    }

    /**
     * @dataProvider rejectedVariableProvider
     * @param array<string, mixed> $variables
     */
    public function testExecuteOmitsRejectedVariableValue(
        string $sentinel,
        array $variables,
        string $safeMessage
    ): void {
        $resolver = new CountingFieldResolver();
        $container = $this->createContainer($resolver);
        $strategy = $this->createPrivacyInputStrategy($container, CountingFieldResolver::class);

        $result = $strategy->execute(
            'mutation Protect($input: PrivacyInput!) { protect(input: $input) }',
            $variables,
            $this->createContext()
        );

        $this->assertSame(0, $resolver->calls);
        $this->assertStringNotContainsString($sentinel, json_encode($result, JSON_THROW_ON_ERROR));
        $this->assertSame([
            'errors' => [[
                'message' => $safeMessage,
                'locations' => [['line' => 1, 'column' => 18]],
            ]],
        ], $result);
    }

    /** @return iterable<string, array{string, array<string, mixed>, string}> */
    public function rejectedVariableProvider(): iterable
    {
        $objectSentinel = 'OBJECT-SENTINEL-2327-NEVER-RETURN';
        yield 'object rejected by nested scalar' => [
            $objectSentinel,
            ['input' => ['nested' => ['subject' => ['secret' => $objectSentinel]]]],
            'Variable "$input" has an invalid value at "input.nested.subject". Expected a value compatible with type "String!".',
        ];

        $scalarSentinel = 'SCALAR-SENTINEL-2327-NEVER-RETURN';
        yield 'scalar rejected by nested input object' => [
            $scalarSentinel,
            ['input' => ['nested' => $scalarSentinel]],
            'Variable "$input" has an invalid value at "input.nested". Expected a value compatible with type "PrivacyNestedInput!".',
        ];

        $listSentinel = 'LIST-SENTINEL-2327-NEVER-RETURN';
        yield 'object rejected at list index' => [
            $listSentinel,
            [
                'input' => [
                    'nested' => ['subject' => 'safe value'],
                    'items' => [
                        ['subject' => 'safe value'],
                        ['subject' => ['secret' => $listSentinel]],
                    ],
                ],
            ],
            'Variable "$input" has an invalid value at "input.items[1].subject". Expected a value compatible with type "String!".',
        ];
    }

    public function testCoercionErrorOmitsCustomScalarExtensions(): void
    {
        $sentinel = 'EXTENSION-SENTINEL-2327-NEVER-RETURN';
        $customScalarError = new class($sentinel) extends \RuntimeException implements ClientAware, ProvidesExtensions {
            public function __construct(private string $sentinel)
            {
                parent::__construct('Custom scalar rejected the value.');
            }

            public function isClientSafe(): bool
            {
                return true;
            }

            public function getExtensions(): array
            {
                return ['rejectedValue' => $this->sentinel];
            }
        };
        $coercionError = CoercionError::make(
            $customScalarError->getMessage(),
            ['nested', 'subject'],
            ['secret' => $sentinel],
            $customScalarError
        );
        $error = new Error(
            'Variable "$input" got an invalid value.',
            null,
            null,
            [],
            null,
            $coercionError,
            $coercionError->getExtensions()
        );
        $strategy = new WebonyxGraphQLStrategy($this->createContainer(new \stdClass()));
        $formatError = new \ReflectionMethod($strategy, 'formatError');

        $result = $formatError->invoke($strategy, $error);

        $this->assertIsArray($result);
        $this->assertStringNotContainsString($sentinel, json_encode($result, JSON_THROW_ON_ERROR));
        $this->assertSame([
            'message' => 'A variable has an invalid value. The value does not match the declared input type.',
        ], $result);
    }

    public function testExecuteKeepsValidationErrorShape(): void
    {
        $strategy = new WebonyxGraphQLStrategy($this->createContainer(new \stdClass()));

        $result = $strategy->execute('{ missingField }', [], $this->createContext());

        $this->assertSame([
            'errors' => [[
                'message' => 'Cannot query field "missingField" on type "Query".',
                'locations' => [['line' => 1, 'column' => 3]],
            ]],
        ], $result);
    }

    public function testExecuteKeepsSafeResolverErrorShape(): void
    {
        $resolver = new class implements FieldResolver {
            /** @param array<string, mixed> $args */
            public function resolve(mixed $rootValue, array $args, ResolverContext $context): mixed
            {
                throw new Error(
                    'Safe resolver failure.',
                    null,
                    null,
                    null,
                    null,
                    null,
                    ['code' => 'SAFE_RESOLVER']
                );
            }
        };

        $resolverClass = get_class($resolver);
        $container = $this->createContainer($resolver);

        $strategy = $this->createPrivacyInputStrategy($container, $resolverClass);

        $result = $strategy->execute(
            'mutation Protect($input: PrivacyInput!) { protect(input: $input) }',
            ['input' => ['nested' => ['subject' => 'safe value']]],
            $this->createContext()
        );

        $this->assertSame([
            'errors' => [[
                'message' => 'Safe resolver failure.',
                'locations' => [['line' => 1, 'column' => 43]],
                'path' => ['protect'],
                'extensions' => ['code' => 'SAFE_RESOLVER'],
            ]],
        ], $result);
    }

    /** @param class-string<FieldResolver> $resolverClass */
    private function createPrivacyInputStrategy(
        InstanceProvider $container,
        string $resolverClass
    ): WebonyxGraphQLStrategy {
        $typeDefinition = new class($resolverClass) implements TypeDefinition {
            /** @param class-string<FieldResolver> $resolverClass */
            public function __construct(private string $resolverClass)
            {
            }

            public function getSdl(): string
            {
                return <<<'GRAPHQL'
                    input PrivacyNestedInput { subject: String! }
                    input PrivacyInput {
                        nested: PrivacyNestedInput!
                        items: [PrivacyNestedInput!]
                    }
                    extend type Mutation { protect(input: PrivacyInput!): Boolean! }
                    GRAPHQL;
            }

            /** @return array<string, array<string, class-string<FieldResolver>>> */
            public function getResolvers(): array
            {
                return [
                    'Mutation' => ['protect' => $this->resolverClass],
                ];
            }
        };

        $strategy = new WebonyxGraphQLStrategy($container);
        $strategy->registerTypeDefinition(fn() => $typeDefinition);

        return $strategy;
    }

    private function createContainer(object $resolver): InstanceProvider
    {
        return new class($resolver) implements InstanceProvider {
            public function __construct(private object $resolver)
            {
            }

            /**
             * @template T of object
             * @param class-string<T> $abstract
             * @return T
             */
            public function get(string $abstract): object
            {
                if (! $this->resolver instanceof $abstract) {
                    throw new \LogicException("No test resolver is registered for {$abstract}.");
                }

                return $this->resolver;
            }
        };
    }

    private function createContext(): ResolverContext
    {
        return new class implements ResolverContext {
            public function getRequest(): Request
            {
                throw new \LogicException('The resolver context request is not used in this test.');
            }
        };
    }
}

final class CountingFieldResolver implements FieldResolver
{
    public int $calls = 0;

    /** @param array<string, mixed> $args */
    public function resolve(mixed $rootValue, array $args, ResolverContext $context): mixed
    {
        $this->calls++;

        return true;
    }
}
